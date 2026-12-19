"""One Chrome sendNativeMessage request per process; stdout is framing only."""
from __future__ import annotations

import os
import select
import struct
import sys
import time
from typing import Any

from .browser_login import backend_url, clean_logins, start_login
from .consent import confirm
from .pending import poll
from .protocol import MAX_MESSAGE, NativeError, decode, encode, extension_from_caller, request
from .storage import consent_lock, covers, forget_grant, grant_name, private_directory, read_grant, save_grant


def _read_exact(fd: int, length: int, deadline: float) -> bytes:
    result = bytearray()
    while len(result) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise NativeError("Chrome request timed out.")
        chunk = os.read(fd, length - len(result))
        if not chunk:
            raise NativeError("Chrome request was incomplete.")
        result.extend(chunk)
    return bytes(result)


def read_message() -> dict[str, Any]:
    deadline = time.monotonic() + 5
    fd = sys.stdin.fileno()
    length = struct.unpack("=I", _read_exact(fd, 4, deadline))[0]
    if not 0 < length <= MAX_MESSAGE:
        raise NativeError("Invalid Chrome request size.")
    return decode(_read_exact(fd, length, deadline))


def handle(extension: str, value: dict[str, Any]) -> dict[str, Any]:
    action, device, scope, auto_actions = request(value)
    name = grant_name(extension, device)
    with private_directory() as (path, root), consent_lock(root):
        if action == "forget":
            forget_grant(root, name)
            clean_logins(root, name)
            return {"ok": True}
        grant = read_grant(root, name)
        if action == "status":
            return {"ok": True, "authorized": covers(grant, scope, auto_actions),
                    "backendUrl": backend_url(root)}
        if action == "login":
            return start_login(root, name, scope, auto_actions)
        if action == "connect":
            if not covers(grant, scope, auto_actions):
                confirm(extension, scope, auto_actions)
                # Fresh confirmation replaces the grant with the displayed v3 scope.
                save_grant(root, name, scope, auto_actions)
            return {"ok": True}
        if not covers(grant, scope, auto_actions):
            raise NativeError("Connect and confirm this device and scope in the local Mac UI first.")
        code = poll(path, root, scope, auto_actions)
        return {"ok": True, "pairingCode": code} if code is not None else {"ok": True}


def main() -> int:
    try:
        if sys.platform != "darwin":
            raise NativeError("Chrome native connection requires macOS.")
        if len(sys.argv) != 2:
            raise NativeError("Chrome caller origin is required.")
        extension = extension_from_caller(sys.argv[1])
        reply = handle(extension, read_message())
    except NativeError as exc:
        reply = {"ok": False, "error": str(exc)}
    except Exception:
        # Protocol requires a nonsecret error, never a traceback containing input,
        # filesystem paths or a pending code. Nothing is logged or sent to stderr.
        reply = {"ok": False, "error": "Local Chrome connection failed safely."}
    raw = encode(reply)
    try:
        sys.stdout.buffer.write(struct.pack("=I", len(raw)) + raw)
        sys.stdout.buffer.flush()
    except OSError:
        # Chrome has gone away; no alternate channel may receive the reply.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
