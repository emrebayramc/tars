"""Validate human-granted Chrome scope on the authenticated pairing channel."""
from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

MANAGED_SCOPE = "all-https"


def web_origin(url: str) -> str:
    if not url or any(ord(char) <= 32 for char in url) or "\\" in url:
        raise ValueError("Expected an absolute HTTP(S) URL without credentials.")
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("Expected an absolute HTTP(S) URL without credentials.")
    host = parsed.hostname.lower().encode("idna").decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    default = 443 if parsed.scheme == "https" else 80
    suffix = f":{port}" if port is not None and port != default else ""
    return f"{parsed.scheme}://{host}{suffix}"


def managed_https_origin(url: str) -> str:
    """Reject authorities that Python and Chrome could interpret differently."""
    if re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise ValueError("Use HTTPS URLs without whitespace, controls or backslashes.")
    origin = web_origin(url)
    parsed = urlsplit(url)
    if (not url.startswith("https://")
            or parsed.netloc != origin[len("https://"):]):
        raise ValueError("Use canonical default-port HTTPS URLs without credentials.")
    host = parsed.hostname or ""
    if "%" in host:
        raise ValueError("Encoded hosts and IPv6 zone identifiers are not supported.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if (not host.isascii() or not labels
                or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", labels[-1])
                or any(char in host for char in "*#/:<>?@[\\]^|%")
                or any(ord(char) <= 32 or ord(char) == 127 for char in host)):
            raise ValueError("Use a canonical HTTPS host.")
    else:
        canonical = f"[{address.compressed}]" if address.version == 6 else str(address)
        if origin != f"https://{canonical}":
            raise ValueError("Use canonical IP addresses.")
    return origin


def managed_grant(body: dict[str, Any]) -> tuple[str, bool]:
    if "managedScope" not in body:
        if "autoActions" in body:
            raise ValueError("autoActions is only accepted in managed mode.")
        return "", False
    if body["managedScope"] != MANAGED_SCOPE or type(body.get("autoActions")) is not bool:
        raise ValueError("Expected all-https scope and boolean autoActions.")
    return MANAGED_SCOPE, body["autoActions"]


def pairing_grant(body: dict[str, Any]) -> tuple[str, str, bool]:
    """Keep legacy origin validation separate from origin-free managed pairing."""
    keys = set(body)
    if keys == {"code", "managedScope", "autoActions"}:
        scope, auto_actions = managed_grant(body)
        return "", scope, auto_actions
    if keys != {"code", "origin"} or not isinstance(body["origin"], str):
        raise ValueError("Invalid pairing fields.")
    origin = web_origin(body["origin"])
    if body["origin"] != origin:
        raise ValueError("Shared origin must be canonical.")
    scope, auto_actions = managed_grant(body)
    return origin, scope, auto_actions
