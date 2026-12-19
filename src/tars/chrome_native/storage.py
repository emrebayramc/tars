"""Same-user, no-symlink consent metadata; never persist device IDs or pairing codes."""
from __future__ import annotations

import fcntl
import hashlib
import os
import pwd
import secrets
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .protocol import MAX_MESSAGE, NativeError, decode, encode, validate_scope

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


def user_home() -> Path:
    if os.getuid() != os.geteuid() or os.getgid() != os.getegid():
        raise NativeError("Run as the local Mac user, without elevated privileges.")
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def open_directory(parent: int, name: str, mode: int, exact: bool, *, create: bool = True) -> int:
    if create:
        try:
            os.mkdir(name, mode, dir_fd=parent)
        except FileExistsError:
            # Existing directories are inspected, never chmodded or replaced.
            pass
    fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
    info = os.fstat(fd)
    permissions = stat.S_IMODE(info.st_mode)
    if info.st_uid != os.getuid() or (permissions != mode if exact else bool(permissions & 0o022)):
        os.close(fd)
        raise NativeError("Local TARS directory ownership or permissions are unsafe.")
    return fd


@contextmanager
def private_directory(*, create: bool = True) -> Iterator[tuple[Path, int]]:
    home = user_home()
    with_fd = os.open(home, _DIRECTORY_FLAGS)
    parent = root = None
    try:
        if os.fstat(with_fd).st_uid != os.getuid():
            raise NativeError("Local home ownership is unsafe.")
        parent = open_directory(with_fd, ".tars", 0o700, False, create=create)
        root = open_directory(parent, "chrome-native", 0o700, True, create=create)
        yield home / ".tars" / "chrome-native", root
    finally:
        if root is not None:
            os.close(root)
        if parent is not None:
            os.close(parent)
        os.close(with_fd)


def check_file(fd: int, mode: int = 0o600) -> None:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != mode or info.st_nlink != 1):
        raise NativeError("Local metadata ownership or permissions are unsafe.")


def read_private(root: int, name: str) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=root)
    except FileNotFoundError:
        return None
    try:
        check_file(fd)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_MESSAGE + 1)
        if not raw or len(raw) > MAX_MESSAGE:
            raise NativeError("Local metadata is invalid.")
        return raw
    finally:
        os.close(fd)


def write_private(root: int, name: str, raw: bytes, mode: int = 0o600) -> None:
    """Atomic writes inside the already verified directory; caller owns the destination."""
    temporary = ".write-" + secrets.token_hex(16)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, mode, dir_fd=root)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        os.replace(temporary, name, src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
    finally:
        os.close(fd)
        try:
            os.unlink(temporary, dir_fd=root)
        except FileNotFoundError:
            # A successful replace already removed the temporary name.
            pass


@contextmanager
def consent_lock(root: int) -> Iterator[None]:
    fd = os.open("consent.lock", os.O_RDWR | os.O_CREAT | _FILE_FLAGS, 0o600, dir_fd=root)
    try:
        check_file(fd)
        deadline = time.monotonic() + 3
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise NativeError("Local consent is busy; no connection was made.") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def grant_name(extension: str, device: str) -> str:
    digest = hashlib.sha256((extension + "\0" + device).encode("ascii")).hexdigest()
    return "grant-" + digest + ".json"


def read_grant(root: int, name: str) -> tuple[str, bool] | None:
    raw = read_private(root, name)
    if raw is None:
        return None
    value = decode(raw)
    if type(value.get("version")) is not int:
        raise NativeError("Local consent metadata is invalid.")
    if value["version"] == 1:
        if (set(value) != {"version", "origins", "allowFills"}
                or not isinstance(value["origins"], list) or not 1 <= len(value["origins"]) <= 8
                or any(not isinstance(origin, str) for origin in value["origins"])
                or type(value["allowFills"]) is not bool):
            raise NativeError("Local consent metadata is invalid.")
        # Retired metadata must not import the application into the tiny native host.
        for origin in value["origins"]:
            try:
                parsed = urlsplit(origin)
                host = (parsed.hostname or "").encode("idna").decode("ascii")
                host = f"[{host}]" if ":" in host else host
                port = parsed.port
                suffix = f":{port}" if port is not None and port != 443 else ""
                canonical = f"https://{host}{suffix}"
            except (ValueError, UnicodeError):
                raise NativeError("Local consent metadata is invalid.") from None
            if (not host or parsed.scheme != "https" or parsed.username is not None
                    or parsed.password is not None or origin != canonical
                    or "*" in origin or "\\" in origin or any(ord(char) <= 32 for char in origin)):
                raise NativeError("Local consent metadata is invalid.")
        if len(set(value["origins"])) != len(value["origins"]):
            raise NativeError("Local consent metadata is invalid.")
        return None
    if value["version"] == 2:
        if set(value) != {"version", "scope", "allowFills"}:
            raise NativeError("Local consent metadata is invalid.")
        validate_scope(value["scope"], value["allowFills"])
        # Retired grants never authorize the broader automatic-actions contract.
        return None
    if set(value) != {"version", "scope", "autoActions"} or value["version"] != 3:
        raise NativeError("Local consent metadata is invalid.")
    return validate_scope(value["scope"], value["autoActions"])


def covers(grant: tuple[str, bool] | None, scope: str, auto_actions: bool) -> bool:
    return grant is not None and grant[0] == scope and (not auto_actions or grant[1])


def save_grant(root: int, name: str, scope: str, auto_actions: bool) -> None:
    scope, auto_actions = validate_scope(scope, auto_actions)
    write_private(root, name, encode({"version": 3, "scope": scope, "autoActions": auto_actions}))


def forget_grant(root: int, name: str) -> None:
    if read_private(root, name) is not None:
        os.unlink(name, dir_fd=root)
        os.fsync(root)
