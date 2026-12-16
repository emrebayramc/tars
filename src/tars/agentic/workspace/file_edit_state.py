"""Version-checked local writes and ownership-checked rollback."""
from __future__ import annotations

import os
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


def _default_create_mode() -> int:
    if os.name == "nt":
        return 0o666
    with _LOCK_GUARD:
        current_umask = os.umask(0o022)
        os.umask(current_umask)
    return 0o666 & ~current_umask


_CREATE_FILE_MODE = _default_create_mode()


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
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".tars_create_", delete=False,
            mode="w", encoding="utf-8", newline="",
        ) as staged:
            staged_path = Path(staged.name)
            staged.write(content)
            staged.flush()
            if os.name != "nt":
                if hasattr(os, "fchmod"):
                    os.fchmod(staged.fileno(), _CREATE_FILE_MODE)
                else:
                    os.chmod(staged_path, _CREATE_FILE_MODE)
            if os.name == "nt":
                # Windows cannot hard-link a file that is still open.
                staged.close()
            os.link(staged_path, path)
    finally:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)
