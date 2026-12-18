"""Select a verified local owner without deleting abandoned socket entries."""
from __future__ import annotations

import ctypes
import errno
import os
import socket
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .protocol import PENDING_NAME, NativeError

_MAX_CANDIDATES = 16
_PROBE_SECONDS = 0.1


def _same_user(peer: socket.socket) -> None:
    # Authenticate the serving process as well as its filesystem entry on Darwin.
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


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


class _Selection:
    def __init__(self, path: Path, root: int, deadline: float) -> None:
        self.path, self.root, self.deadline = path, root, deadline
        self.entries: dict[str, os.stat_result] = {}
        self.stale: set[str] = set()

    def directory(self) -> None:
        directory = os.stat(self.path, follow_symlinks=False)
        if not stat.S_ISDIR(directory.st_mode) or _identity(directory) != _identity(os.fstat(self.root)):
            raise NativeError("Local connection directory changed.")

    def names(self) -> set[str]:
        return {name for name in os.listdir(self.root) if PENDING_NAME.fullmatch(name)}

    def unchanged(self, name: str, *, missing: bool = False) -> bool:
        try:
            after = _socket_info(self.root, name)
        except FileNotFoundError:
            if missing:
                return False
            raise NativeError("Pending connection owner disappeared.") from None
        if _identity(self.entries[name]) != _identity(after):
            raise NativeError("Pending connection owner changed.")
        return True

    def connect(self, peer: socket.socket, name: str) -> bool:
        self.directory()
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise NativeError("Pending connection selection timed out.")
        peer.settimeout(min(_PROBE_SECONDS, remaining))
        try:
            peer.connect(str(self.path / name))
        except OSError as exc:
            # Only these connect failures prove a previously verified entry stale.
            # Timeout, permission errors and all other outcomes remain uncertain.
            if exc.errno not in (errno.ECONNREFUSED, errno.ENOENT):
                raise NativeError("Pending connection owner liveness is uncertain.") from exc
            self.directory()
            self.unchanged(name, missing=exc.errno == errno.ENOENT)
            return False
        self.directory()
        self.unchanged(name)
        _same_user(peer)
        return True

    def verify(self) -> None:
        self.directory()
        current = self.names()
        if current - self.entries.keys() or self.entries.keys() - current - self.stale:
            raise NativeError("Pending connection selection changed.")
        for name in self.entries:
            if name not in self.stale:
                self.unchanged(name)
            elif self.unchanged(name, missing=True):
                # A same-inode socket can start listening after a refused probe.
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    if self.connect(probe, name):
                        raise NativeError("Another pending connection owner became live.")
        self.directory()
        if self.names() != current:
            raise NativeError("Pending connection selection changed.")


@contextmanager
def pending_owner(
    path: Path, root: int, deadline: float,
) -> Iterator[tuple[socket.socket, Callable[[], None]] | None]:
    selection = _Selection(path, root, deadline)
    selection.directory()
    names = selection.names()
    if len(names) > _MAX_CANDIDATES:
        raise NativeError("Too many pending TARS sockets; resolve them in the local app first.")
    # Verify every entry before probing any socket. Unsafe entries are never skipped.
    selection.entries = {name: _socket_info(root, name) for name in sorted(names)}
    with ExitStack() as stack:
        owner = None
        for name in selection.entries:
            peer = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            if not selection.connect(peer, name):
                selection.stale.add(name)
                peer.close()
            elif owner is not None:
                raise NativeError("Multiple pending TARS sessions; choose one in the local app first.")
            else:
                owner = peer
        selection.verify()
        yield (owner, selection.verify) if owner is not None else None
