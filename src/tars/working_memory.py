"""Harness-owned compact snapshot for `state['_working_memory']` (context-window task 1)."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any

_MAX_OPEN_FILES_LIST = 16
_MAX_OPEN_FILES_CHARS = 1200
_MAX_ERROR_CHARS = 600

# Cache git snapshot per workspace to avoid repeated expensive git probes across adjacent turns.
_GIT_SNAPSHOT_CACHE_TTL = 60.0
_git_snapshot_cache_lock = threading.Lock()
_git_snapshot_cache: dict[str, tuple[float, dict[str, str]]] = {}


def _run_git(cwd: str, *args: str, timeout: int = 8) -> str:
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode != 0:
        return ""
    return (r.stdout or "").strip()


def _git_snapshot(cwd: str) -> dict[str, str]:
    """Compute a minimal git snapshot for `cwd`.

    IMPORTANT: To avoid per-turn git probes we keep this minimal. When a probe is
    necessary the *only* probe performed for branch discovery is exactly:
    `git branch --show-current` with an 8s timeout. Head/upstream/status are
    intentionally omitted from the fallback probe to keep the snapshot cheap and
    deterministic. CI-provided environment variables remain the preferred fast-path
    and are handled at the cached-layer call site.
    """
    branch_out = _run_git(cwd, "branch", "--show-current")
    if not branch_out:
        return {}
    return {"branch": branch_out}


def _git_snapshot_cached(cwd: str) -> dict[str, str]:
    """Return a cached git snapshot for `cwd` when available and fresh.

    Strategy:
    - If explicit environment variables provide branch/head/upstream (common in CI),
      use them and avoid any git probe.
    - Otherwise, return a recently cached snapshot when available.
    - On cache miss only, run the minimal git probe as the fallback.
    """
    # Fast-path: CI or environment-provided branch/head info avoids git calls entirely.
    env_branch = (
        os.environ.get("GIT_BRANCH")
        or os.environ.get("CI_COMMIT_REF_NAME")
        or os.environ.get("GITHUB_REF_NAME")
    )
    env_head = (
        os.environ.get("GIT_HEAD")
        or os.environ.get("CI_COMMIT_SHA")
        or os.environ.get("GITHUB_SHA")
    )
    env_upstream = os.environ.get("GIT_UPSTREAM")
    if env_branch or env_head or env_upstream:
        snap: dict[str, str] = {}
        if env_branch:
            snap["branch"] = env_branch
        if env_head:
            # prefer short sha when possible
            snap["head"] = env_head[:8]
        if env_upstream:
            snap["upstream"] = env_upstream
        # Note: git_status is not available from env; leave it absent to keep the snapshot small
        return snap

    key = str(cwd or "")
    now = time.monotonic()
    with _git_snapshot_cache_lock:
        entry = _git_snapshot_cache.get(key)
        if entry is not None:
            ts, value = entry
            if now - ts < _GIT_SNAPSHOT_CACHE_TTL:
                return dict(value)  # return a shallow copy
    # Miss: compute and store. Keep a single, minimal git probe as the fallback only.
    snap = _git_snapshot(cwd)
    with _git_snapshot_cache_lock:
        _git_snapshot_cache[key] = (now, dict(snap))
    return snap


def _last_assistant_error_line(history: list[dict[str, Any]]) -> str:
    for m in reversed(history):
        if m.get("role") != "assistant":
            continue
        content = m.get("content")
        if not isinstance(content, str):
            continue
        line = content.strip()
        if line.startswith("ERROR:"):
            return line[:_MAX_ERROR_CHARS]
    return ""


def inject_working_memory_snapshot(state: dict[str, Any]) -> None:
    """Replace `state['_working_memory']` with a small dict for this turn, or remove it if empty."""
    snap: dict[str, str] = {}
    wd = state.get("working_dir") or ""
    if wd:
        # Use the cached git snapshot to avoid a git call every turn.
        snap.update(_git_snapshot_cached(wd))

    ide = state.get("_ide_context")
    if isinstance(ide, dict) and ide:
        active = ide.get("active_file")
        if isinstance(active, dict):
            path = active.get("path")
            if isinstance(path, str) and path.strip():
                snap["active_file"] = path.strip()
        raw_open = ide.get("open_files")
        if isinstance(raw_open, list) and raw_open:
            paths = [str(x).strip() for x in raw_open if str(x).strip()][: _MAX_OPEN_FILES_LIST]
            joined = ", ".join(paths)
            if len(raw_open) > len(paths):
                joined += f", …(+{len(raw_open) - len(paths)} more)"
            if len(joined) > _MAX_OPEN_FILES_CHARS:
                joined = joined[: _MAX_OPEN_FILES_CHARS] + "…"
            snap["open_files"] = joined

    err = _last_assistant_error_line(state.get("history") or [])
    if err:
        snap["last_error"] = err

    if snap:
        state["_working_memory"] = snap
    else:
        state.pop("_working_memory", None)
