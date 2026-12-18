"""Poll one explicitly opted-in pending owner; do not scan ports or start owners."""
from __future__ import annotations

import time
from pathlib import Path

from .pending_owner import pending_owner
from .protocol import MAX_MESSAGE, PAIRING_CODE, NativeError, decode, encode


def poll(path: Path, root: int, scope: str, auto_actions: bool) -> str | None:
    deadline = time.monotonic() + 3
    with pending_owner(path, root, deadline) as selected:
        if selected is None:
            return None
        peer, verify = selected
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NativeError("Pending connection selection timed out; no pairing was requested.")
        peer.settimeout(remaining)
        peer.sendall(encode({"scope": scope, "autoActions": auto_actions}) + b"\n")
        response = bytearray()
        while b"\n" not in response:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NativeError("Pending connection owner did not respond in time.")
            peer.settimeout(remaining)
            chunk = peer.recv(min(4096, MAX_MESSAGE + 1 - len(response)))
            if not chunk:
                raise NativeError("Pending connection owner closed without a reply.")
            response.extend(chunk)
            if len(response) > MAX_MESSAGE:
                raise NativeError("Pending connection reply is too large.")
        if response.count(b"\n") != 1 or not response.endswith(b"\n"):
            raise NativeError("Pending connection reply is invalid.")
        verify()
    value = decode(bytes(response[:-1]))
    if set(value) == {"error"} and isinstance(value["error"], str):
        # Owner errors are untrusted data and may contain private values.
        raise NativeError("Pending connection owner declined pairing.")
    code = value.get("pairingCode")
    if set(value) != {"pairingCode"} or not isinstance(code, str):
        raise NativeError("Pending connection reply is invalid.")
    match = PAIRING_CODE.fullmatch(code)
    if not match or int(match.group(1)) > 65535:
        raise NativeError("Pending pairing code is invalid.")
    return code
