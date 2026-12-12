from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

ContentRevision = tuple[int, int, int]
ReadCacheValue = tuple[str, tuple[int, ContentRevision | None]]


def read_content_revision(
    content: str, *, mtime_ns: int = 0, size: int | None = None
) -> ContentRevision:
    """Live-file revision combines stat metadata with a stable content digest."""
    digest = int.from_bytes(hashlib.sha256(content.encode("utf-8")).digest()[:8], "big")
    return (mtime_ns, len(content) if size is None else size, digest)


def path_revision(state: dict[str, Any] | None, resolved: str) -> int:
    """Return TARS's mutation-aware revision for a path in the active turn."""
    if state is None:
        return 0
    revisions = state.get("_evidence_path_revisions") or {}
    try:
        return max(0, int(revisions.get(resolved, 0)))
    except (AttributeError, TypeError, ValueError):
        return 0


def mark_path_revision_changed(state: dict[str, Any] | None, resolved: str) -> int:
    """Invalidate replay evidence for a path after a tool mutation."""
    if state is None:
        return 0
    revisions = state.setdefault("_evidence_path_revisions", {})
    next_revision = path_revision(state, resolved) + 1
    revisions[resolved] = next_revision
    state["_revision_replay_invalidations"] = int(
        state.get("_revision_replay_invalidations") or 0
    ) + 1
    return next_revision


def replay_cache_metrics(state: dict[str, Any] | None) -> dict[str, int]:
    """Return bounded counters exported with context-inspector records."""
    if state is None:
        return {
            "cache_hits": 0,
            "cache_revision_misses": 0,
            "revision_invalidations": 0,
        }
    return {
        "cache_hits": int(state.get("_revision_replay_cache_hits") or 0),
        "cache_revision_misses": int(state.get("_revision_replay_cache_misses") or 0),
        "revision_invalidations": int(state.get("_revision_replay_invalidations") or 0),
    }


def check_already_read(
    resolved: str,
    start: int,
    end: int | None,
    total_lines: int,
    state: dict[str, Any] | None,
    *,
    hydrate_read_output: Callable[[str, int, int], str | None],
    content_revision: ContentRevision | None = None,
) -> str | None:
    """Return prior content only when this exact range was already read successfully.

    PURE check — does NOT mutate state. Recording a read happens via
    ``record_read`` ONLY after the read actually returned content.
    """
    if state is None:
        return None
    reads: dict[str, list[tuple[int, int]]] = state.get("_reads_this_turn") or {}
    eff_end = end if end is not None else total_lines
    prev = reads.get(resolved, [])
    read_revisions: dict[str, ContentRevision] = state.get("_read_revisions_this_turn") or {}
    for ps, pe in prev:
        if ps != start or pe != eff_end:
            continue
        if (
            content_revision is not None
            and read_revisions.get(read_cache_key(resolved, ps, pe)) != content_revision
        ):
            continue
        hydrated = hydrate_read_output(resolved, start, eff_end)
        if hydrated:
            return hydrated
        return None
    return None


def read_cache_key(resolved: str, start: int, end: int | None) -> str:
    return f"{resolved}:{start}:{end if end is not None else 'full'}"


def cached_read_result(
    resolved: str,
    start: int,
    end: int | None,
    state: dict[str, Any] | None,
    content_revision: ContentRevision | None = None,
) -> str | None:
    if state is None:
        return None
    key = read_cache_key(resolved, start, end)
    cache: dict[str, ReadCacheValue] = state.get("_read_results_this_turn") or {}
    cached = cache.get(key)
    if cached is None:
        return None
    if not isinstance(cached, tuple) or len(cached) != 2:
        cache.pop(key, None)
        return None
    result, revision = cached
    if revision != (path_revision(state, resolved), content_revision):
        cache.pop(key, None)
        state["_revision_replay_cache_misses"] = int(
            state.get("_revision_replay_cache_misses") or 0
        ) + 1
        return None
    state["_revision_replay_cache_hits"] = int(
        state.get("_revision_replay_cache_hits") or 0
    ) + 1
    return result


def record_read_result(
    resolved: str,
    start: int,
    end: int | None,
    content: str,
    state: dict[str, Any] | None,
    content_revision: ContentRevision | None = None,
) -> None:
    if state is None:
        return
    key = read_cache_key(resolved, start, end)
    cache: dict[str, ReadCacheValue] = state.setdefault("_read_results_this_turn", {})
    cache[key] = (content, (path_revision(state, resolved), content_revision))


def record_read(
    resolved: str,
    start: int,
    end: int | None,
    total_lines: int,
    state: dict[str, Any] | None,
    content_revision: ContentRevision | None = None,
) -> None:
    """Record a SUCCESSFUL read range so future reads of the same range get deduped."""
    if state is None:
        return
    reads: dict[str, list[tuple[int, int]]] = state.setdefault("_reads_this_turn", {})
    eff_end = end if end is not None else total_lines
    reads.setdefault(resolved, []).append((start, eff_end))
    if content_revision is not None:
        state.setdefault("_read_revisions_this_turn", {})[
            read_cache_key(resolved, start, eff_end)
        ] = content_revision


def read_result_indicates_success(content: str) -> bool:
    """Deterministic test for whether a read_file result holds real content."""
    return not content.startswith("ERROR")
