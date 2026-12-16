"""Version-checked local writes and ownership-checked rollback."""
from __future__ import annotations

import os
import secrets
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakValueDictionary


class FileChangedError(OSError):
    pass


def _version(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    content: str | bytes
    version: tuple
    mode: int
    uid: int
    gid: int


_LOCKS = WeakValueDictionary()
_LOCK_GUARD = threading.Lock()


@contextmanager
def lock_edit_paths(paths):
    with _LOCK_GUARD:
        locks = []
        for path in sorted({str(Path(path).resolve()) for path in paths}):
            lock = _LOCKS.get(path)
            if lock is None:
                lock = threading.RLock()
                _LOCKS[path] = lock
            locks.append(lock)
    with ExitStack() as stack:
        for lock in locks:
            stack.enter_context(lock)
        yield


def read_snapshot(path, *, binary=False):
    path = Path(path)
    options = {} if binary else {"encoding": "utf-8", "newline": ""}
    with path.open("rb" if binary else "r", **options) as source:
        before = os.fstat(source.fileno())
        content = source.read()
        after = os.fstat(source.fileno())
    if _version(before) != _version(after):
        raise FileChangedError(f"File changed while reading: {path}")
    return FileSnapshot(
        path, content, _version(after), after.st_mode, after.st_uid, after.st_gid,
    )


def require_unchanged(snapshot):
    current = read_snapshot(snapshot.path, binary=True)
    expected = snapshot.content
    if isinstance(expected, str):
        expected = expected.encode("utf-8")
    if current.version != snapshot.version or current.content != expected:
        raise FileChangedError(f"File changed since preparation; newer content preserved: {snapshot.path}")


def replace_snapshot(snapshot, content):
    """Check the baseline immediately before replacement; callers hold path locks.

    Other applications do not participate in these locks. This is an optimistic
    conflict check, not a filesystem compare-and-swap or a multi-file transaction.
    """
    path = snapshot.path
    staged_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".tars_bulk_", suffix=path.suffix, delete=False,
            mode="w", encoding="utf-8", newline="",
        ) as staged:
            staged_path = Path(staged.name)
            staged.write(content)
            staged.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(staged.fileno(), snapshot.mode)
            else:
                os.chmod(staged_path, snapshot.mode)
            if hasattr(os, "fchown"):
                os.fchown(staged.fileno(), snapshot.uid, snapshot.gid)
            require_unchanged(snapshot)
            if os.name == "nt":
                # Windows cannot rename a file that is still open.
                staged.close()
                os.replace(staged_path, path)
                version = _version(os.stat(path))
            else:
                os.replace(staged_path, path)
                version = _version(os.fstat(staged.fileno()))
        return FileSnapshot(path, content, version, snapshot.mode, snapshot.uid, snapshot.gid)
    finally:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)


def create_file(path, content):
    path = Path(path)
    staged_path = None
    try:
        for _ in range(16):
            candidate = path.parent / f".tars_create_{secrets.token_hex(8)}.tmp"
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
                staged_path = candidate
                break
            except FileExistsError:
                continue
        if staged_path is None:
            raise FileExistsError(f"Could not allocate temporary file in {path.parent}")
        try:
            staged_fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
        except BaseException:
            os.close(fd)
            raise
        with staged_fh as staged:
            staged.write(content)
            staged.flush()
        os.link(staged_path, path)
    finally:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)
