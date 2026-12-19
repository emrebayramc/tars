"""Strict, bounded bootstrap messages shared by the native host and consent store."""
from __future__ import annotations

import json
import re
from typing import Any

MANAGED_SCOPE = "all-https"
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


def validate_scope(scope: Any, auto_actions: Any) -> tuple[str, bool]:
    if scope != MANAGED_SCOPE or type(auto_actions) is not bool:
        raise NativeError("Expected all-https scope and a boolean auto-actions scope.")
    return MANAGED_SCOPE, auto_actions


def request(value: dict[str, Any]) -> tuple[str, str, str, bool]:
    action = value.get("action")
    if action not in ("connect", "poll", "forget", "status", "login"):
        raise NativeError("Unknown action.")
    required = {"action", "deviceId"}
    if action != "forget":
        required |= {"scope", "autoActions"}
    device = value.get("deviceId")
    if set(value) != required or not isinstance(device, str) or not DEVICE_ID.fullmatch(device):
        raise NativeError("Invalid request fields or device identity.")
    scope, auto_actions = validate_scope(value["scope"], value["autoActions"]) if action != "forget" else ("", False)
    return action, device, scope, auto_actions
