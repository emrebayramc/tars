"""Strict, bounded bootstrap messages shared by the native host and consent store."""
from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlsplit

MAX_MESSAGE = 16_384
EXTENSION_ID = re.compile(r"[a-p]{32}\Z")
DEVICE_ID = re.compile(r"[0-9a-f]{64}\Z")
PENDING_NAME = re.compile(r"pending-[0-9a-f]{32}\.sock\Z")
PAIRING_CODE = re.compile(r"([1-9][0-9]{0,4})\.[0-9a-f]{32}\Z")


class NativeError(Exception):
    """Only fixed, nonsecret messages may be passed to this exception."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise NativeError("Duplicate message fields.")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise NativeError("Invalid JSON value.")


def decode(raw: bytes) -> dict[str, Any]:
    if not 0 < len(raw) <= MAX_MESSAGE:
        raise NativeError("Invalid message size.")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise NativeError("Invalid JSON message.") from None
    if not isinstance(value, dict):
        raise NativeError("Expected a JSON object.")
    return value


def encode(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def extension_from_caller(caller: str) -> str:
    prefix = "chrome-extension://"
    if not caller.startswith(prefix) or not caller.endswith("/"):
        raise NativeError("Invalid Chrome caller.")
    extension = caller[len(prefix):-1]
    if not EXTENSION_ID.fullmatch(extension):
        raise NativeError("Invalid Chrome caller.")
    return extension


def canonical_origin(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii() or len(value) > 300:
        raise NativeError("Use canonical default-port HTTPS origins.")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if (parsed.scheme != "https" or not host or parsed.username is not None
                or parsed.password is not None or parsed.port is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError
        if ":" in host:
            # Bracketed IPv6 is canonical only in its compressed lowercase form.
            authority = "[" + ipaddress.IPv6Address(host).compressed + "]"
        else:
            if len(host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError
            if re.fullmatch(r"[0-9.]+", host):
                authority = str(ipaddress.IPv4Address(host))
            else:
                # Chrome interprets a numeric/hex final label as an IPv4 address.
                # Reject alternate encodings rather than remembering a different origin.
                if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", host.rsplit(".", 1)[-1]):
                    raise ValueError
                authority = host
        if value != "https://" + authority:
            raise ValueError
    except ValueError:
        raise NativeError("Use canonical default-port HTTPS origins.") from None
    return value


def scope(origins: Any, allow_fills: Any) -> tuple[list[str], bool]:
    if type(allow_fills) is not bool or not isinstance(origins, list) or not 1 <= len(origins) <= 8:
        raise NativeError("Expected 1–8 distinct HTTPS origins and a boolean fill scope.")
    checked = [canonical_origin(origin) for origin in origins]
    if len(set(checked)) != len(checked):
        raise NativeError("Origins must be distinct.")
    return checked, allow_fills


def request(value: dict[str, Any]) -> tuple[str, str, list[str], bool]:
    action = value.get("action")
    if action not in ("connect", "poll", "forget"):
        raise NativeError("Unknown action.")
    required = {"action", "deviceId"}
    if action != "forget":
        required |= {"origins", "allowFills"}
    device = value.get("deviceId")
    if set(value) != required or not isinstance(device, str) or not DEVICE_ID.fullmatch(device):
        raise NativeError("Invalid request fields or device identity.")
    origins, fills = scope(value["origins"], value["allowFills"]) if action != "forget" else ([], False)
    return action, device, origins, fills
