from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

from tars.agentic.workspace.file_safety import _DEFAULT_READ_MAX_LINES, _resolve_path
from tars.agentic.workspace.tool_file_ops import (
    _invalidate_read_cache,
    _maybe_activate_skill_from_read_path,
    _read_result_indicates_success,
    _record_read,
    _record_read_result,
)
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")

_FULL_FILE_SENTINEL = 999_999

_DEDUP_HARD_LIMITS = {
    "Grep": (4000, "Repeating Greps wastes the iteration budget. Read the files you already located."),
    "Glob": (3000, "Same Glob already produced results. Pick the file you need from the prior listing and read it."),
    "SemanticSearch": (
        3500,
        "SemanticSearch already returned hits for this concept. Read the top files instead of re-searching.",
    ),
}

_SEARCH_INVALIDATING_TOOLS = frozenset({
    "Write", "MultiFileBulkStrReplace", "Delete", "Shell", "CheckoutCommand",
})


def _normalize_dedup_args(fn_name: str, fn_args: dict[str, Any]) -> str:
    if fn_name == "Grep":
        pat = (fn_args.get("pattern") or "").strip()
        path = (fn_args.get("path") or "").strip()
        include = (fn_args.get("include") or "").strip()
        return f"Grep|{pat}|{path}|{include}"
    if fn_name == "Glob":
        pat = (fn_args.get("pattern") or "").strip()
        path = (fn_args.get("path") or "").strip()
        return f"Glob|{pat}|{path}"
    if fn_name == "SemanticSearch":
        q = " ".join((fn_args.get("query") or "").strip().lower().split())
        return f"SemanticSearch|{q}"
    return ""


def _hydrate_read_output_for_path(
    state: dict[str, Any],
    resolved: str,
    start: int | None = None,
    end: int | None = None,
) -> str | None:

    import tars.agentic.workspace.read_file_helpers as _read_file_helpers
    cwd = state.get("working_dir") or os.getcwd()
    for entry in reversed(state.get("_turn_function_chain") or []):
        sig = _read_file_helpers.read_signature_from_chain_entry(entry, cwd)
        if sig is None:
            continue
        entry_resolved, entry_start, entry_end = sig
        if entry_resolved != resolved:
            continue
        if start is not None and entry_start != start:
            continue
        if end is not None and entry_end != end:
            continue
        output = str(entry.get("output") or "")
        if output and not output.startswith("ERROR:"):
            return output
        artifact = entry.get("artifact_path")
        if isinstance(artifact, str) and artifact:
            return Path(artifact).read_text(encoding="utf-8")
    return None


def _check_dedup_search(
    fn_name: str,
    fn_args: dict[str, Any],
    state: dict[str, Any] | None,
    tc_id: str,
) -> dict[str, Any] | None:
    import tars.agentic.evidence.tool_evidence as _tool_evidence
    if state is None or fn_name not in _DEDUP_HARD_LIMITS:
        return None
    sig = _normalize_dedup_args(fn_name, fn_args)
    if not sig:
        return None
    seen: dict[str, int] = state.setdefault("_search_dedup", {})
    seen[sig] = seen.get(sig, 0) + 1
    if seen[sig] <= 1:
        return None

    entry = _tool_evidence._chain_entry_for_dedup_sig(state, fn_name, fn_args)
    if entry:
        chain = state.get("_turn_function_chain") or []
        previous_index = next(
            (index for index in range(len(chain) - 1, -1, -1)
             if chain[index].get("call_id") == entry.get("call_id")), -1,
        )
        if any(item.get("name") in _SEARCH_INVALIDATING_TOOLS
               and item.get("execution_status") != "not_executed"
               and not str(item.get("output") or "").startswith(("ERROR:", "BLOCKED:"))
               for item in chain[previous_index + 1:]):
            seen[sig] = 1
            state.get("_search_duplicate_hits", {}).pop(sig, None)
            return None
        call_id = str(entry.get("call_id") or "")
        output = str(entry.get("output") or "")
        if not output:
            artifact = entry.get("artifact_path")
            if isinstance(artifact, str) and artifact:
                output = Path(artifact).read_text(encoding="utf-8")
        if output:
            repeat_count = _tool_evidence._duplicate_tool_count(state, "_search_duplicate_hits", sig)
            if repeat_count >= 2:
                return {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": (
                        f"DUPLICATE {fn_name} BLOCKED: the same search already returned results in {call_id}. "
                        "Use that prior output or read a specific file from it; do not repeat the same discovery query."
                    ),
                }
            return {
                "role": "tool",
                "tool_call_id": tc_id,
                "content": _tool_evidence._cached_tool_result_message(fn_name, call_id, output),
            }
    seen[sig] = max(0, seen[sig] - 1)
    return None


def _str_replace_streak_reset(state: dict[str, Any] | None, resolved_path: str) -> None:
    if state is None:
        return
    streak: dict[str, int] = state.setdefault("_str_replace_streak", {})
    streak.pop(resolved_path, None)


def _str_replace_failure_record(
    state: dict[str, Any] | None,
    resolved_path: str,
    output: str,
) -> None:
    if state is None:
        return
    if output.startswith("ERROR:") and "\nedit_failure_kind=request;" in output:
        return
    failures: dict[str, int] = state.setdefault("_str_replace_failure_counts", {})
    if output.startswith("ERROR:"):
        failures[resolved_path] = failures.get(resolved_path, 0) + 1
        _invalidate_read_cache(resolved_path, state)
        turn_scratch(state).setdefault("_edit_recovery_after", {})[resolved_path] = len(
            state.get("_turn_function_chain") or []
        )
    elif output.startswith("Replaced") or output.startswith("Applied"):
        failures.pop(resolved_path, None)


def _str_replace_failure_reset(state: dict[str, Any] | None, resolved_path: str) -> None:
    if state is None:
        return
    failures: dict[str, int] = state.setdefault("_str_replace_failure_counts", {})
    failures.pop(resolved_path, None)
    (turn_scratch(state).get("_edit_recovery_after") or {}).pop(resolved_path, None)


def _multi_file_paths(fn_args: dict[str, Any], cwd: str) -> list[str]:
    files = fn_args.get("files")
    if not isinstance(files, list):
        return []
    paths: list[str] = []
    for file in files:
        if not isinstance(file, dict):
            continue
        path_arg = file.get("path") or file.get("file_path")
        if isinstance(path_arg, str) and path_arg:
            paths.append(str(Path(_resolve_path(path_arg, cwd)).resolve()))
    return paths


def _check_str_replace_failure_loop(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if fn_name != "MultiFileBulkStrReplace" or state is None:
        return None
    paths = _multi_file_paths(fn_args, cwd)
    if not paths:
        return None
    failures_by_path = state.get("_str_replace_failure_counts") or {}
    failures = max((int(failures_by_path.get(path) or 0) for path in paths), default=0)
    if failures == 0:
        return None
    return {
        "role": "tool",
        "tool_call_id": tc_id,
        "content": (
            f"BLOCKED: {failures} MultiFileBulkStrReplace preflight failure(s). "
            "Obtain fresh exact Read evidence for these affected paths before rebuilding "
            f"one corrected atomic batch: "
            + ", ".join(path for path in paths if failures_by_path.get(path)) + ". "
            "Duplicate paths must be consolidated explicitly; remove no-op edits. "
            "Do not guess old_str variants or repeat broad discovery."
        ),
    }


def _check_str_replace_streak(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Block the Nth+ consecutive str_replace on the same path within one turn."""
    if fn_name != "MultiFileBulkStrReplace" or state is None:
        return None
    return None


_GREP_DUMP_PATTERNS = frozenset({
    "", "^", "$", "^$", ".*", ".+", "^.*$", "^.+$", "^.*", ".*$",
})
_GREP_DUMP_RE = re.compile(r"^\^\.\{0,\d+\}\$$")


def _is_grep_as_read(pattern: str, include: str | None) -> bool:
    if not isinstance(pattern, str):
        return False
    p = pattern.strip()
    if p in _GREP_DUMP_PATTERNS:
        pass
    elif _GREP_DUMP_RE.match(p):
        pass
    else:
        return False
    if not isinstance(include, str) or not include:
        return False
    if any(ch in include for ch in "*?[]"):
        return False
    return True


def _check_grep_as_read(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any],
) -> dict[str, Any] | None:
    if fn_name != "Grep":
        return None
    pattern = fn_args.get("pattern", "")
    include = fn_args.get("include") or fn_args.get("glob")
    if not _is_grep_as_read(pattern, include):
        return None
    path_arg = fn_args.get("path") or ""
    if path_arg:
        target = Path(_resolve_path(path_arg, cwd)) / include
    else:
        target = Path(_resolve_path(include, cwd))
    resolved = str(target.resolve())
    reads = state.get("_reads_this_turn") or {}
    if resolved in reads:
        reads.pop(resolved, None)
    cache = state.get("_read_results_this_turn") or {}
    for key in list(cache):
        if key.startswith(f"{resolved}:"):
            cache.pop(key, None)
    msg = (
        f"GREP-AS-READ BLOCKED: pattern '{pattern}' against file '{include}' "
        "is a whole-file dump. Use live Read on that file instead. "
        "Grep is for substring search, not for "
        "re-dumping a file's content."
    )
    _log.info(
        "grep_as_read: redirected pattern=%r include=%s -> Read on %s",
        pattern, include, resolved,
    )
    return {"role": "tool", "tool_call_id": tc_id, "content": msg}


def _invalidate_remote_write_reads(
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any],
) -> None:
    """Invalidate retained snapshots on writes; live reads must reach the checkout."""
    if fn_name in ("MultiFileBulkStrReplace", "Write", "Delete"):
        path_args = _multi_file_paths(fn_args, cwd) if fn_name == "MultiFileBulkStrReplace" else [
            str(Path(_resolve_path(fn_args.get("path") or fn_args.get("file_path") or "", cwd)).resolve())
        ]
        for resolved in path_args:
            _invalidate_read_cache(resolved, state)


def _record_remote_read_result(
    fn_name: str,
    fn_args: dict[str, Any],
    content: str,
    cwd: str,
    state: dict[str, Any],
) -> None:
    """Record a remote read AFTER the client returned content, only on success."""
    if fn_name != "Read":
        return
    if not _read_result_indicates_success(content):
        return
    path_arg = fn_args.get("path", "")
    resolved = str(Path(_resolve_path(path_arg, cwd)).resolve())
    start = max(1, fn_args.get("start_line") or 1)
    end = fn_args.get("end_line") or _DEFAULT_READ_MAX_LINES
    _record_read_result(resolved, start, end, content, state)
    _record_read(resolved, start, end, _FULL_FILE_SENTINEL, state)
    _maybe_activate_skill_from_read_path(resolved, state)


def _is_tool_result_artifact_path(resolved: Path, cwd: str) -> bool:
    """True when the path points at a tool-result artifact TARS wrote itself.

    Truncation archives the full tool output on whichever machine assembled the
    result, which in remote mode is the backend — but file tools dispatch to the
    IDE. The truncation notice therefore advertised a path the IDE could not
    open ("File not found" in a real session),
    so these lookups have to be served server-side like packaged skills are.
    """
    for base in (Path(cwd or os.getcwd()), Path(os.getcwd())):
        try:
            artifact_dir = (base / ".tars" / "tool-results").resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved.is_relative_to(artifact_dir):
            return True
    return False


def _remote_read_should_execute_server_side(
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
) -> bool:
    """Return True when a remote file lookup targets server-owned files.

    Covers packaged skills and tool-result artifacts: both live on the backend
    filesystem, so dispatching to the IDE bridge would always miss. Grep counts
    too, because paging a 170k archive by pattern is the natural move and
    routing it to the client turned recovery back into a re-run loop.
    """
    if fn_name not in {"Read", "Grep"}:
        return False
    path_arg = fn_args.get("path") or fn_args.get("file_path") or ""
    if not isinstance(path_arg, str) or not path_arg:
        return False
    try:
        resolved = Path(_resolve_path(path_arg, cwd)).resolve()
        if _is_tool_result_artifact_path(resolved, cwd):
            return True
        if fn_name != "Read":
            return False
        packaged_skills_dir = (Path(__file__).resolve().parents[2] / "skills").resolve()
        return resolved.suffix.lower() == ".md" and resolved.is_relative_to(packaged_skills_dir)
    except (OSError, RuntimeError, ValueError):
        return False
