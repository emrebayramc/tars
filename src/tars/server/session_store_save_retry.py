from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

_SAVE_DEFERRED_RETRY_SECONDS = 30.0
_SAVE_DEFERRED_RETRY_BACKOFF_SEC = 0.25
_SAVE_DEFERRED_RETRY_MAX_SLEEP_SEC = 2.0


def _path_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _deferred_session_save_retry(
    *,
    tmp: Path,
    target: Path,
    original_target_signature: tuple[int, int] | None,
    session_id: str,
    log: logging.Logger,
    save_lock: Any = None,
    commit_allowed: Callable[[], bool] | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    deadline = time.monotonic() + _SAVE_DEFERRED_RETRY_SECONDS
    sleep_s = _SAVE_DEFERRED_RETRY_BACKOFF_SEC
    while True:
        with save_lock if save_lock is not None else nullcontext():
            if commit_allowed is not None and not commit_allowed():
                log.warning(
                    "session save: abandoned stale deferred retry for %s", session_id,
                )
                break
            current_signature = _path_signature(target)
            if current_signature != original_target_signature:
                log.warning(
                    "session save: abandoned deferred retry for %s because target changed",
                    session_id,
                )
                break
            try:
                tmp.replace(target)
            except PermissionError as exc:
                log.warning(
                    "session save: deferred retry still blocked for %s: %s",
                    session_id,
                    exc,
                )
            except FileNotFoundError:
                log.warning("session save: deferred retry tmp vanished for %s: %s", session_id, tmp)
                return
            else:
                if on_commit is not None:
                    on_commit()
                log.info("session save: deferred retry succeeded for %s", session_id)
                return
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(sleep_s, max(0.0, deadline - now)))
        sleep_s = min(sleep_s * 2, _SAVE_DEFERRED_RETRY_MAX_SLEEP_SEC)
    try:
        tmp.unlink(missing_ok=True)
    except OSError as cleanup_exc:
        log.warning("session save: failed to clean up deferred tmp %s: %s", tmp, cleanup_exc)


def defer_session_save_retry(
    *,
    tmp: Path,
    target: Path,
    session_id: str,
    log: logging.Logger,
    save_lock: Any = None,
    commit_allowed: Callable[[], bool] | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    thread = threading.Thread(
        target=_deferred_session_save_retry,
        kwargs={
            "tmp": tmp,
            "target": target,
            "original_target_signature": _path_signature(target),
            "session_id": session_id,
            "log": log,
            "save_lock": save_lock,
            "commit_allowed": commit_allowed,
            "on_commit": on_commit,
        },
        name=f"tars-session-save-retry-{session_id[:8]}",
        daemon=True,
    )
    thread.start()
