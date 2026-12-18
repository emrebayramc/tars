"""Learned mappings from checkout paths to stable Git repository identities.

The same repository is checked out at different absolute paths on every machine
that touches it: the IDE, the relay, and container workspaces. Hashing the path
therefore splits one repository into several identities. This registry records
the Git remote observed for a path so those checkouts collapse into one.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

_STORE_ENV = "TARS_REPOSITORY_IDENTITY_STORE"
_REMOTE_CACHE_TTL_SECONDS = 300.0

_lock = threading.RLock()
_identities: dict[str, str] = {}
_store_path: Path | None = None
_remote_cache: dict[str, tuple[float, str | None]] = {}
_generation = 0


def identity_generation() -> int:
    """Change marker for caches holding identities derived from this registry."""
    with _lock:
        return _generation


def identity_store_path(*, working_dir: str) -> Path:
    configured = (os.environ.get(_STORE_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(working_dir).expanduser().resolve() / ".tars" / "repository_identities.json"


def configure_identity_store(*, working_dir: str) -> None:
    global _store_path, _generation
    path = identity_store_path(working_dir=working_dir)
    with _lock:
        _store_path = path
        _identities.clear()
        _identities.update(_load(path))
        _generation += 1


def _load(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    recorded = data.get("identities")
    if not isinstance(recorded, dict):
        return {}
    return {
        key: value
        for key, value in recorded.items()
        if isinstance(key, str) and isinstance(value, str) and key and value
    }


def _persist_locked() -> None:
    if _store_path is None:
        return
    _store_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"identities": dict(sorted(_identities.items()))}
    temporary = _store_path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(_store_path)


def recorded_identity(path: str) -> str | None:
    with _lock:
        return _identities.get(path)


def record_identity(path: str, identity: str) -> None:
    global _generation
    if not path or not identity:
        return
    with _lock:
        if _identities.get(path) == identity:
            return
        _identities[path] = identity
        _generation += 1
        _persist_locked()


def local_remote_url(path: str) -> str | None:
    """Return ``origin``'s URL for a checkout that lives on this machine."""
    now = time.monotonic()
    with _lock:
        cached = _remote_cache.get(path)
        if cached is not None and now - cached[0] < _REMOTE_CACHE_TTL_SECONDS:
            return cached[1]
    url = _read_remote_url(path)
    with _lock:
        _remote_cache[path] = (now, url)
    return url


def _read_remote_url(path: str) -> str | None:
    if not path or "\x00" in path:
        return None
    root = os.path.realpath(path)
    root_prefix = root if root.endswith(os.sep) else root + os.sep
    git_marker = os.path.normpath(os.path.join(root, ".git"))
    if not git_marker.startswith(root_prefix):
        return None
    if not os.path.exists(git_marker):
        return None
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None
