"""Per-session JSONL append writer for TARS transcripts."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import stat
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Lock
from typing import Any, TextIO

from tars.transcripts.retention import (
    reserve_transcript_space,
    storage_lock,
    transcript_byte_budget,
)

_log = logging.getLogger("tars.transcripts")

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")
_MAX_SEGMENT_BYTES = 4 * 1024 * 1024
_write_slots = BoundedSemaphore(16)
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tars-transcripts")
_submission_lock = Lock()
_latest_writes: dict[Path, Future[None]] = {}


def _home_transcript_dir() -> Path:
    return Path.home() / ".tars" / "transcripts"


def _default_dir() -> Path:
    override = os.environ.get("TARS_TRANSCRIPTS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _home_transcript_dir()


TRANSCRIPTS_DIR = _default_dir()


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _validate_session_id(session_id: str) -> None:
    if not _SESSION_ID_RE.match(session_id):
        raise ValueError(
            f"transcripts: refusing to write — session_id {session_id!r} fails validation "
            f"(must match {_SESSION_ID_RE.pattern}). This prevents path traversal."
        )


def transcript_path_for(session_id: str, *, base_dir: Path | None = None) -> Path:
    _validate_session_id(session_id)
    root = base_dir if base_dir is not None else _default_dir()
    return root / f"{session_id}.jsonl"


def _previous_segment(path: Path) -> Path:
    return path.with_suffix(".previous.jsonl")


def _segment_byte_limit(budget: int) -> int:
    return min(_MAX_SEGMENT_BYTES, budget // 2)


@contextmanager
def open_transcript_segments(session_id: str) -> Iterator[list[TextIO]]:
    """Open legacy and current segments without racing in-process rotation."""
    current = Path(os.path.abspath(transcript_path_for(session_id)))
    legacy_dir = os.environ.get("TARS_LEGACY_TRANSCRIPTS_DIR", "").strip()
    legacy = transcript_path_for(
        session_id, base_dir=Path(legacy_dir).expanduser() if legacy_dir else _home_transcript_dir()
    )
    with _submission_lock:
        pending = _latest_writes.get(current)
    if pending is not None:
        pending.result()

    segments: list[TextIO] = []
    with ExitStack() as stack:
        def open_segments(path: Path) -> None:
            for segment in (_previous_segment(path), path):
                try:
                    source = segment.open(encoding="utf-8", errors="replace")
                except FileNotFoundError:
                    continue
                segments.append(stack.enter_context(source))

        if Path(os.path.abspath(legacy)) != current:
            open_segments(legacy)
        with storage_lock:
            open_segments(current)
        yield segments


def _replace_with_staged_segment(path: Path, line: bytes) -> None:
    staged: Path | None = None
    try:
        # Retention accounts for the stage even if a shutdown leaves it behind.
        with NamedTemporaryFile(dir=path.parent, suffix=".jsonl", prefix=".transcript-", delete=False) as fh:
            staged = Path(fh.name)
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        staged.replace(path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _append_segment(path: Path, line: bytes, budget: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        size = 0
    else:
        if not stat.S_ISREG(metadata.st_mode):
            _log.warning("transcripts: refusing to append to non-regular file %s", path)
            return
        size = metadata.st_size
    rotation = _previous_segment(path) if size and size + len(line) > _segment_byte_limit(budget) else None
    reservation = reserve_transcript_space(path, len(line), budget, rotation=rotation)
    if not reservation.fits:
        _log.warning("transcripts: no space within retention limits for %s; event not recorded", path)
        return
    if rotation is not None:
        if reservation.keep_rotated:
            path.replace(rotation)
        else:
            _replace_with_staged_segment(path, line)
            rotation.unlink(missing_ok=True)
            return
    with path.open("ab") as fh:
        fh.write(line)


def _write_event(path: Path, line: bytes, budget: int) -> None:
    with storage_lock:
        try:
            _append_segment(path, line, budget)
        except OSError as exc:
            _log.error("transcripts: failed to store event for %s: %s", path, exc)


def _write_done(path: Path, future: Future[None]) -> None:
    with _submission_lock:
        if _latest_writes.get(path) is future:
            del _latest_writes[path]
    _write_slots.release()
    future.result()


def append_event(session_id: str, event: dict[str, Any], *, base_dir: Path | None = None) -> None:
    """Queue one diagnostic event without doing storage I/O on the caller's thread.

    Encode before enqueueing so later mutations cannot change the recorded event.
    """
    budget = transcript_byte_budget()
    if budget is None or budget == 0:
        return
    path = Path(os.path.abspath(transcript_path_for(session_id, base_dir=base_dir)))
    enriched = {"ts": _now_iso(), **event}
    try:
        encoded = (json.dumps(enriched, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    except (TypeError, ValueError):
        _log.exception(
            "transcripts: refusing to write non-JSON-serializable event for %s",
            session_id,
        )
        raise
    if len(encoded) > _segment_byte_limit(budget):
        _log.warning("transcripts: event exceeds byte limit for %s; not recorded", path)
        return
    if not _write_slots.acquire(blocking=False):
        _log.warning("transcripts: write backlog is full for %s; event not recorded", path)
        return
    try:
        with _submission_lock:
            future = _executor.submit(_write_event, path, encoded, budget)
            _latest_writes[path] = future
    except BaseException:
        _write_slots.release()
        raise
    future.add_done_callback(partial(_write_done, path))


def record_user(
    session_id: str,
    content: str,
    *,
    turn_id: int | None = None,
    turn_uid: str = "",
    base_dir: Path | None = None,
) -> None:
    event: dict[str, Any] = {"role": "user", "content": content}
    if turn_id is not None:
        event["turn_id"] = turn_id
    if turn_uid:
        event["turn_uid"] = turn_uid
    append_event(session_id, event, base_dir=base_dir)


def record_assistant(
    session_id: str,
    content: str,
    *,
    turn_id: int | None = None,
    turn_uid: str = "",
    tag: str = "",
    extras: dict[str, Any] | None = None,
    base_dir: Path | None = None,
) -> None:
    event: dict[str, Any] = {"role": "assistant", "content": content}
    if turn_id is not None:
        event["turn_id"] = turn_id
    if turn_uid:
        event["turn_uid"] = turn_uid
    if tag:
        event["tag"] = tag
    if extras:
        event["extras"] = extras
    append_event(session_id, event, base_dir=base_dir)
