"""Poll one explicitly opted-in pending owner; do not scan ports or start owners."""
from __future__ import annotations

import ctypes
import os
import socket
import stat
import time
from pathlib import Path

from .protocol import MAX_MESSAGE, PAIRING_CODE, PENDING_NAME, NativeError, decode, encode


def _same_user(peer: socket.socket) -> None:
    # Darwin's getpeereid authenticates the process serving the connected socket,
    # not merely the owner of its filesystem entry. No third-party dependency.
    libc = ctypes.CDLL(None, use_errno=True)
    function = libc.getpeereid
    function.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
    function.restype = ctypes.c_int
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    if function(peer.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0 or uid.value != os.getuid():
        raise NativeError("Pending connection owner is not the local Mac user.")


def _socket_info(root: int, name: str) -> os.stat_result:
    info = os.stat(name, dir_fd=root, follow_symlinks=False)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise NativeError("Pending connection socket is not private.")
    return info


def _pending_names(root: int) -> list[str]:
    return [name for name in os.listdir(root) if PENDING_NAME.fullmatch(name)]


def poll(path: Path, root: int, origins: list[str], fills: bool) -> str | None:
    names = _pending_names(root)
    if not names:
        return None
    if len(names) != 1:
        raise NativeError("Multiple pending TARS sessions; choose one in the local app first.")
    name = names[0]
    before = _socket_info(root, name)
    directory = os.stat(path, follow_symlinks=False)
    opened = os.fstat(root)
    if not stat.S_ISDIR(directory.st_mode) or (directory.st_dev, directory.st_ino) != (opened.st_dev, opened.st_ino):
        raise NativeError("Local connection directory changed.")
    deadline = time.monotonic() + 3
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(3)
        peer.connect(str(path / name))
        _same_user(peer)
        after = _socket_info(root, name)
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise NativeError("Pending connection owner changed.")
        if _pending_names(root) != [name]:
            raise NativeError("Pending connection selection changed; no pairing was requested.")
        peer.settimeout(max(0.001, deadline - time.monotonic()))
        peer.sendall(encode({"origins": origins, "allowFills": fills}) + b"\n")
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
    if _pending_names(root) != [name]:
        raise NativeError("Pending connection selection changed; no pairing code was returned.")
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
