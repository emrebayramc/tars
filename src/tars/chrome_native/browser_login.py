"""Private browser-login challenges shared by the tiny host and local server."""
from __future__ import annotations

import hashlib
import math
import os
import re
import secrets
import time
from typing import Any

from .protocol import NativeError, decode, encode, validate_scope
from .storage import read_private, write_private

STATE = re.compile(r"[0-9a-f]{64}\Z")
GRANT_NAME = re.compile(r"grant-[0-9a-f]{64}\.json\Z")
LOGIN_NAME = re.compile(r"login-[0-9a-f]{64}\.json\Z")
BACKEND_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})\Z")


def backend_url(root: int) -> str:
    raw = read_private(root, "backend.json")
    if raw is None:
        return ""
    value = decode(raw)
    url = value.get("url")
    match = BACKEND_URL.fullmatch(url) if isinstance(url, str) else None
    if (set(value) != {"version", "url", "pid"} or type(value["version"]) is not int
            or value["version"] != 1 or type(value["pid"]) is not int or value["pid"] <= 0
            or not isinstance(url, str)):
        raise NativeError("Local backend metadata is invalid.")
    if match is None or not 1 <= int(match[1]) <= 65535:
        # IPv6 listeners are recorded accurately but not covered by Chrome host permissions.
        return ""
    try:
        os.kill(value["pid"], 0)
    except (ProcessLookupError, PermissionError):
        return ""
    return url


def login_name(state: str) -> str:
    if not isinstance(state, str) or not STATE.fullmatch(state):
        raise NativeError("Invalid login state.")
    return "login-" + hashlib.sha256(state.encode("ascii")).hexdigest() + ".json"


def read_login(root: int, name: str) -> dict[str, Any]:
    raw = read_private(root, name)
    if raw is None:
        raise NativeError("Login expired or was already used. Log in again from Chrome.")
    value = decode(raw)
    grant = value.get("grantName")
    expiry = value.get("expiresAt")
    if (set(value) != {"version", "grantName", "scope", "autoActions", "expiresAt"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(grant, str) or not GRANT_NAME.fullmatch(grant)
            or type(expiry) not in (int, float) or not math.isfinite(expiry)):
        raise NativeError("Local login metadata is invalid.")
    validate_scope(value["scope"], value["autoActions"])
    return value


def valid_login(root: int, state: str) -> dict[str, Any]:
    value = read_login(root, login_name(state))
    now = time.time()
    if not now < value["expiresAt"] <= now + 120:
        raise NativeError("Login expired. Log in again from Chrome.")
    return value


def clean_logins(root: int, grant: str | None = None) -> None:
    # Verified reads reject symlinks and unsafe files; never unlink an unchecked entry.
    for name in os.listdir(root):
        if LOGIN_NAME.fullmatch(name):
            value = read_login(root, name)
            if value["expiresAt"] <= time.time() or value["grantName"] == grant:
                os.unlink(name, dir_fd=root)
    os.fsync(root)


def start_login(root: int, grant: str, scope: str, auto_actions: bool) -> dict[str, Any]:
    url = backend_url(root)
    if not url:
        raise NativeError("No running local TARS backend found. Start tars serve first.")
    if not GRANT_NAME.fullmatch(grant):
        raise NativeError("Invalid local grant identity.")
    clean_logins(root, grant)
    state = secrets.token_hex(32)
    write_private(root, login_name(state), encode({
        "version": 1, "grantName": grant, "scope": scope,
        "autoActions": auto_actions, "expiresAt": time.time() + 120,
    }))
    return {"ok": True, "loginUrl": f"{url}/connect?state={state}", "backendUrl": url}
