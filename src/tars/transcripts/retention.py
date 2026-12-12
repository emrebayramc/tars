"""Transcript folder retention by age, file count, and bytes."""

from __future__ import annotations

import logging
import os
import stat
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import NamedTuple

_log = logging.getLogger("tars.transcripts.retention")

_DEFAULT_MAX_FILES = 200
_DEFAULT_MAX_AGE_DAYS = 30
_DEFAULT_MAX_BYTES = 128 * 1024 * 1024
storage_lock = Lock()


class TranscriptReservation(NamedTuple):
    fits: bool
    keep_rotated: bool = False


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw)


@lru_cache(maxsize=1)
def _parse_byte_budget(raw: str) -> int | None:
    if not raw:
        return _DEFAULT_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        _log.error("TARS_TRANSCRIPT_MAX_BYTES must be a nonnegative integer; transcript writes disabled")
        return None
    return value


def transcript_byte_budget() -> int | None:
    return _parse_byte_budget(os.environ.get("TARS_TRANSCRIPT_MAX_BYTES", "").strip())


def _candidate_files(base_dir: Path) -> list[tuple[Path, os.stat_result]]:
    files: list[tuple[Path, os.stat_result]] = []
    try:
        children = list(base_dir.iterdir())
    except FileNotFoundError:
        return files
    for path in children:
        if path.suffix != ".jsonl":
            continue
        try:
            metadata = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(metadata.st_mode):
            files.append((path, metadata))
    return sorted(files, key=lambda item: (item[1].st_mtime_ns, item[0].name))


def _unlink_segment(path: Path) -> bool | None:
    """Return whether a file was deleted, or None if removal was blocked."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        _log.error("retention: failed to unlink transcript %s: %s", path, exc)
        return None
    return True


def enforce_retention(
    *,
    base_dir: Path,
    max_files: int | None = None,
    max_age_days: int | None = None,
    max_bytes: int | None = None,
) -> int:
    """Prune the oldest transcript segments and return the number deleted."""
    budget = max_bytes if max_bytes is not None else transcript_byte_budget()
    if budget is None:
        return 0
    with storage_lock:
        deleted, _ = _prune(base_dir, max_files, max_age_days, budget)
    return deleted


def reserve_transcript_space(
    path: Path, size: int, budget: int, *, rotation: Path | None = None
) -> TranscriptReservation:
    """Make room for an append under the caller's storage lock."""
    _, reservation = _prune(path.parent, None, None, budget, target=path, size=size, rotation=rotation)
    return reservation


def _prune(
    base_dir: Path,
    max_files: int | None,
    max_age_days: int | None,
    max_bytes: int,
    *,
    target: Path | None = None,
    size: int = 0,
    rotation: Path | None = None,
) -> tuple[int, TranscriptReservation]:
    cap_files = (
        max_files
        if max_files is not None
        else _env_int("TARS_TRANSCRIPT_MAX_FILES", _DEFAULT_MAX_FILES)
    )
    cap_age = (
        max_age_days
        if max_age_days is not None
        else _env_int("TARS_TRANSCRIPT_MAX_AGE_DAYS", _DEFAULT_MAX_AGE_DAYS)
    )
    cutoff = time.time() - (cap_age * 86400)
    deleted = 0
    files: list[tuple[Path, os.stat_result]] = []
    for path, metadata in _candidate_files(base_dir):
        if metadata.st_mtime < cutoff:
            removed = _unlink_segment(path)
            if removed is not None:
                deleted += int(removed)
                continue
        files.append((path, metadata))

    keep_rotated = False
    pending_files = int(target is not None and all(path != target for path, _ in files))
    if rotation is not None:
        # Budget the post-rotation layout without touching retained segments.
        current = next((metadata for path, metadata in files if path == target), None)
        keep_rotated = (
            current is not None and current.st_mtime >= cutoff
            and 2 <= cap_files and current.st_size + size <= max_bytes
        )
        replaced = [(path, metadata) for path, metadata in files if path in (target, rotation)]
        if keep_rotated and current is not None:
            size += current.st_size
        else:
            # Both old segments are still on disk while the replacement is staged.
            size += sum(metadata.st_size for _, metadata in replaced)
        pending_files = 1 + int(keep_rotated)
        files = [(path, metadata) for path, metadata in files if path not in (target, rotation)]
    can_evict_to_fit = pending_files <= cap_files and size <= max_bytes
    remaining_bytes = size + sum(metadata.st_size for _, metadata in files)
    remaining_files = len(files) + pending_files
    for path, metadata in files:
        if not can_evict_to_fit or (remaining_files <= cap_files and remaining_bytes <= max_bytes):
            break
        if metadata.st_mtime < cutoff:
            continue  # Expiry already tried this file.
        removed = _unlink_segment(path)
        if removed is None:
            continue
        deleted += int(removed)
        # A pruned append target is recreated by the pending write.
        if path != target:
            remaining_files -= 1
        remaining_bytes -= metadata.st_size

    if deleted:
        _log.info("retention: pruned %d transcripts under %s", deleted, base_dir)
    return deleted, TranscriptReservation(
        remaining_files <= cap_files and remaining_bytes <= max_bytes, keep_rotated
    )
