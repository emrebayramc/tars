"""Validate the human-selected managed Chrome grant, never model tool options."""
from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit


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


def managed_origin(origin: str) -> str:
    if (not isinstance(origin, str) or not origin.startswith("https://")
            or web_origin(origin) != origin or urlsplit(origin).port is not None):
        raise ValueError("Managed origins must be exact canonical HTTPS origins at the default port.")
    host = urlsplit(origin).hostname or ""
    if "%" in host:
        raise ValueError("Managed origins do not accept encoded hosts or IPv6 zone identifiers.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if (not host.isascii() or not labels
                or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", labels[-1])
                or any(char in host for char in "*#/:<>?@[\\]^|%")
                or any(ord(char) <= 32 or ord(char) == 127 for char in host)):
            raise ValueError("Managed origins require canonical hosts without wildcards.")
    else:
        canonical = f"[{address.compressed}]" if address.version == 6 else str(address)
        if origin != f"https://{canonical}":
            raise ValueError("Managed origins require canonical IP addresses.")
    return origin


def managed_grant(body: dict[str, Any]) -> tuple[tuple[str, ...], bool]:
    """Called only on the authenticated extension pairing channel."""
    if "managedOrigins" not in body:
        if "allowFills" in body:
            raise ValueError("allowFills is only accepted in managed mode.")
        return (), False
    origins = body["managedOrigins"]
    if (not isinstance(origins, list) or not 1 <= len(origins) <= 8
            or any(not isinstance(origin, str) for origin in origins)):
        raise ValueError("managedOrigins must contain 1-8 distinct canonical HTTPS origins.")
    canonical = tuple(managed_origin(origin) for origin in origins)
    if len(set(canonical)) != len(canonical) or body.get("origin") != canonical[0]:
        raise ValueError("Managed origins must be distinct and origin must equal the first.")
    fills = body.get("allowFills", False)
    if type(fills) is not bool:
        raise ValueError("allowFills must be a boolean.")
    return canonical, fills
