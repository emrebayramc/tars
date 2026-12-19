"""User-owned native opt-in, gated by an established local backend binding."""
from __future__ import annotations

import errno
import ipaddress
import os
import socket
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Capture before workspace plugins load; workspace settings never grant native access.
_PROCESS_MODE = os.environ.get("TARS_CHROME_PAIRING_UI", "")
_binding: tuple[int, socket.socket] | None = None
_single_user = False


@contextmanager
def local_backend_binding(listener: socket.socket) -> Iterator[None]:
    """Only the startup owner supplies the actual bound socket; never an env flag."""
    global _binding, _single_user
    previous = _binding, _single_user
    _binding, _single_user = (os.getpid(), listener), False
    try:
        yield
    finally:
        _binding, _single_user = previous


def configure_backend_users(*, user_ids: set[str]) -> None:
    """Use the same resolved identity set as the backend's authentication config."""
    global _single_user
    _single_user = len(user_ids) == 1


def _trusted_local_backend() -> bool:
    if sys.platform != "darwin" or not _single_user or _binding is None:
        return False
    pid, listener = _binding
    if pid != os.getpid() or listener.family not in {socket.AF_INET, socket.AF_INET6}:
        return False
    try:
        if listener.fileno() < 0 or listener.type != socket.SOCK_STREAM:
            return False
        address = listener.getsockname()
        if not ipaddress.ip_address(address[0]).is_loopback or address[1] <= 0:
            return False
        try:
            listener.getpeername()
        except OSError as exc:
            if exc.errno != errno.ENOTCONN:
                return False
        else:
            return False
        try:
            return bool(listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))
        except OSError as exc:
            # Darwin may not expose SO_ACCEPTCONN for Uvicorn's bound socket.
            return exc.errno == errno.ENOPROTOOPT
    except (OSError, ValueError):
        # Closed or unestablished bindings cannot authorize marker activation.
        return False


def local_backend_url() -> str:
    """Expose only the trusted startup listener, including its actual port."""
    if not _trusted_local_backend():
        return ""
    assert _binding is not None
    address = _binding[1].getsockname()
    host = address[0]
    host = f"[{host}]" if ":" in host else host
    return f"http://{host}:{address[1]}"


def freeze_pairing_configuration() -> str:
    """Return the launch override captured before workspace configuration loads."""
    return _PROCESS_MODE


def native_pairing_directory() -> Path:
    """Resolve the OS user's home, never workspace-controlled HOME or cwd."""
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".tars" / "chrome-native"


def _enabled_marker() -> bool:
    """Read only the fixed, private home marker, without creating or repairing it."""
    descriptors: list[int] = []
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        home = os.open(native_pairing_directory().parent.parent, directory_flags)
        descriptors.append(home)
        parent = os.open(".tars", directory_flags, dir_fd=home)
        descriptors.append(parent)
        parent_info = os.fstat(parent)
        if parent_info.st_uid != os.getuid() or stat.S_IMODE(parent_info.st_mode) & 0o022:
            return False
        directory = os.open("chrome-native", directory_flags, dir_fd=parent)
        descriptors.append(directory)
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return False
        marker = os.open("enabled-v1", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        descriptors.append(marker)
        info = os.fstat(marker)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 7):
            return False
        return os.read(marker, 8) == b"native\n"
    except (OSError, KeyError):
        # Missing, inaccessible or unsafe opt-in is disabled, never repaired.
        return False
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def configured_pairing_mode() -> str:
    """Explicit process settings override the marker, including manual modes."""
    if _PROCESS_MODE:
        return _PROCESS_MODE
    return "native" if _trusted_local_backend() and _enabled_marker() else ""
