from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from tars.agentic.workspace.file_edit_state import decode_text
from tars.agentic.workspace.file_safety import (
    _DEFAULT_READ_MAX_LINES,
    _OUTLINE_GATE_THRESHOLD,
    _modularity_guard_for_local_read,
    _read_file_apply_line_char_budget,
    _read_file_result_char_budget,
    _resolve_path,
)
from tars.agentic.workspace.read_dedup import (
    cached_read_result as _cached_read_result_core,
)
from tars.agentic.workspace.read_dedup import (
    check_already_read as _check_already_read_core,
)
from tars.agentic.workspace.read_dedup import (
    read_content_revision as _read_content_revision,
)
from tars.agentic.workspace.read_dedup import (
    read_result_indicates_success as _read_result_indicates_success_core,
)
from tars.agentic.workspace.read_dedup import (
    record_read as _record_read_core,
)
from tars.agentic.workspace.read_dedup import (
    record_read_result as _record_read_result_core,
)
from tars.agentic.workspace.tool_file_mutations import _invalidate_read_cache as _invalidate_read_cache_core
from tars.file_outline import outline_file


def _invalidate_read_cache(
    resolved: str,
    state: dict[str, Any] | None,
    *,
    revision_changed: bool = False,
) -> None:
    _invalidate_read_cache_core(resolved, state, revision_changed=revision_changed)

_log = logging.getLogger("tars.agentic")

_BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg",
    ".pdf", ".zip", ".gz", ".tar", ".bz2", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".o", ".a",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv",
    ".pyc", ".pyo", ".class", ".wasm",
})


def _check_already_read(
    resolved: str,
    start: int,
    end: int | None,
    total_lines: int,
    state: dict[str, Any] | None,
    content_revision: tuple[int, int, int] | None = None,
) -> str | None:
    """Return prior content only when this exact range was already read successfully.

    PURE check — does NOT mutate state. Recording a read happens via
    `_record_read` ONLY after the read actually returned content. This split
    matters: if the read fails (ENOENT, binary, dedup miss in remote mode),
    we must not pre-record it, otherwise the agent's natural retry hits a
    stale 'ALREADY READ' reminder and gets stuck.

    Cursor tolerates re-reads. TARS may hydrate an identical repeated read to
    avoid a remote round-trip, but an overlapping different range must execute
    normally; otherwise a top-of-file request can receive a prior lower slice.
    """
    from tars.agentic.tools.tool_dedup import _hydrate_read_output_for_path

    return _check_already_read_core(
        resolved,
        start,
        end,
        total_lines,
        state,
        hydrate_read_output=lambda resolved_path, s, e: _hydrate_read_output_for_path(
            state or {},
            resolved_path,
            s,
            e,
        ),
        content_revision=content_revision,
    )


def _cached_read_result(
    resolved: str, start: int, end: int | None, state: dict[str, Any] | None,
    content_revision: tuple[int, int, int] | None = None,
) -> str | None:
    return _cached_read_result_core(resolved, start, end, state, content_revision)


def _record_read_result(
    resolved: str,
    start: int,
    end: int | None,
    content: str,
    state: dict[str, Any] | None,
    content_revision: tuple[int, int, int] | None = None,
) -> None:
    _record_read_result_core(resolved, start, end, content, state, content_revision)


def _record_read(
    resolved: str,
    start: int,
    end: int | None,
    total_lines: int,
    state: dict[str, Any] | None,
    content_revision: tuple[int, int, int] | None = None,
) -> None:
    _record_read_core(resolved, start, end, total_lines, state, content_revision)


def _maybe_activate_skill_from_read_path(
    resolved_path: str, state: dict[str, Any] | None
) -> None:
    if state is None:
        return
    from tars.skills.runtime_state import mark_skill_active_from_read

    activated = mark_skill_active_from_read(state, skill_path=resolved_path)
    if activated:
        _log.info("skills: activated %s via read path %s", activated, resolved_path)


def _read_result_indicates_success(content: str) -> bool:
    """Deterministic test for whether a read_file result holds real content.

    Failures we observed and MUST NOT cache: 'ERROR: File not found',
    'ERROR: Binary file', 'ERROR: <spawn message>', and the remote-execution
    fallback messages. They all start with 'ERROR'. Successful reads start
    with the right-padded `LINE_NUMBER|` prefix or the `FILE TOO LARGE`
    outline header.
    """
    return _read_result_indicates_success_core(content)


def _exec_read_file(
    path: str,
    cwd: str,
    start_line: int | None,
    end_line: int | None,
    state: dict[str, Any] | None = None,
) -> str:
    resolved = _resolve_path(path, cwd)
    p = Path(resolved)
    if p.is_dir():
        entries = sorted(p.iterdir())
        lines = []
        for e in entries[:200]:
            suffix = "/" if e.is_dir() else ""
            lines.append(f"{e.name}{suffix}")
        return "Directory entries:\n" + "\n".join(lines) if lines else "(empty directory)"

    if not p.exists():
        return f"ERROR: File not found: {resolved}"

    if p.suffix.lower() in _BINARY_EXTENSIONS:
        size = p.stat().st_size
        return f"ERROR: Binary file ({p.suffix}, {size} bytes). Cannot display as text: {resolved}"

    data = p.read_bytes()
    try:
        content, _ = decode_text(data)
    except UnicodeDecodeError:
        content = data.decode("utf-8", errors="replace")
    stat = p.stat()
    content_revision = _read_content_revision(
        content, mtime_ns=stat.st_mtime_ns, size=stat.st_size
    )
    all_lines = content.splitlines()
    total_n = len(all_lines)
    budget = _read_file_result_char_budget()

    resolved_path = str(p.resolve())
    guard_notice = _modularity_guard_for_local_read(resolved_path, total_n, state, content)
    if start_line is not None or end_line is not None:
        s = max(1, start_line or 1) - 1
        requested_start = start_line or 1
        if end_line == 0:
            end_line = None
        if end_line is not None and end_line < requested_start:
            requested_start, end_line = end_line, requested_start
            s = max(1, requested_start) - 1
        if end_line is not None and end_line <= s:
            return (
                f"ERROR: end_line ({end_line}) must be greater than start_line "
                f"({requested_start}) for {resolved} ({total_n} lines)."
            )
        e = min(end_line or total_n, total_n)
        cached = _cached_read_result(resolved_path, s + 1, e, state, content_revision)
        if cached:
            _maybe_activate_skill_from_read_path(resolved_path, state)
            return cached
        reminder = _check_already_read(resolved_path, s + 1, e, total_n, state, content_revision)
        if reminder:
            _maybe_activate_skill_from_read_path(resolved_path, state)
            return reminder
        selected = all_lines[s:e]
        numbered = [f"{i+s+1:6d}|{line}" for i, line in enumerate(selected)]
        result = _read_file_apply_line_char_budget(
            numbered,
            budget,
            total_lines_in_file=total_n,
            requested_start=requested_start,
            requested_end_line=e,
        )
        result = result + guard_notice
        _record_read_result(resolved_path, s + 1, e, result, state, content_revision)
        _record_read(resolved_path, s + 1, e, total_n, state, content_revision)
        _maybe_activate_skill_from_read_path(resolved_path, state)
        return result

    if total_n >= _OUTLINE_GATE_THRESHOLD:
        cached = _cached_read_result(resolved_path, 1, None, state, content_revision)
        if cached:
            _maybe_activate_skill_from_read_path(resolved_path, state)
            return cached
        outline_text = outline_file(Path(resolved)) or "(no symbols found)"
        result = (
            f"FILE TOO LARGE ({total_n} lines — cap is {_OUTLINE_GATE_THRESHOLD}) — "
            "showing outline instead.\n"
            "Read ONE targeted slice per section you actually need — do NOT "
            "paginate the whole file with "
            "successive read_file(start_line=..., end_line=...) calls. "
            "Adjacent-range re-reads of the same file "
            "are the #1 cause of context-blowup stream failures.\n\n"
            f"{outline_text}"
        )
        result = result + guard_notice
        _record_read_result(resolved_path, 1, None, result, state, content_revision)
        _record_read(resolved_path, 1, None, total_n, state, content_revision)
        _maybe_activate_skill_from_read_path(resolved_path, state)
        return result

    default_end = min(total_n, _DEFAULT_READ_MAX_LINES)
    cached = _cached_read_result(resolved_path, 1, default_end, state, content_revision)
    if cached:
        _maybe_activate_skill_from_read_path(resolved_path, state)
        return cached
    reminder = _check_already_read(resolved_path, 1, default_end, total_n, state, content_revision)
    if reminder:
        _maybe_activate_skill_from_read_path(resolved_path, state)
        return reminder
    selected = all_lines[:default_end]
    numbered = [f"{i+1:6d}|{line}" for i, line in enumerate(selected)]
    result = _read_file_apply_line_char_budget(
        numbered,
        budget,
        total_lines_in_file=total_n,
        requested_start=1,
        requested_end_line=None,
    )
    result = result + guard_notice
    _record_read_result(resolved_path, 1, default_end, result, state, content_revision)
    _record_read(resolved_path, 1, default_end, total_n, state, content_revision)
    _maybe_activate_skill_from_read_path(resolved_path, state)
    return result


def _exec_file_outline(path: str, cwd: str) -> str:
    resolved = _resolve_path(path, cwd)
    return outline_file(Path(resolved))
