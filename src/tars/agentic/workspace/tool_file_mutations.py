from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from tars.agentic.workspace.file_safety import (
    _line_count,
    _modularity_guard_deferred_edit_block,
    _resolve_path,
)
from tars.agentic.workspace.read_dedup import mark_path_revision_changed as _mark_path_revision_changed


def _invalidate_read_cache(
    resolved: str,
    state: dict[str, Any] | None,
    *,
    revision_changed: bool = False,
) -> None:
    if state is None:
        return
    if revision_changed:
        _mark_path_revision_changed(state, resolved)
    reads: dict[str, list[tuple[int, int]]] = state.setdefault("_reads_this_turn", {})
    reads.pop(resolved, None)
    read_revisions: dict[str, tuple[int, int, int]] = state.setdefault(
        "_read_revisions_this_turn", {}
    )
    cache: dict[str, tuple[str, tuple[int, tuple[int, int, int] | None]]] = state.setdefault(
        "_read_results_this_turn", {}
    )
    for key in list(cache):
        if key.startswith(f"{resolved}:"):
            cache.pop(key)
            read_revisions.pop(key, None)
    pinned = state.get("_tool_result_context_pinned_call_ids")
    if not isinstance(pinned, list):
        return
    cwd = state.get("working_dir") or os.getcwd()
    stale_call_ids: set[str] = set()
    for entry in state.get("_turn_function_chain") or []:
        if entry.get("name") != "Read":
            continue
        call_id = str(entry.get("call_id") or "")
        if call_id not in pinned:
            continue
        try:
            args = json.loads(entry.get("arguments_json") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict):
            continue
        path_arg = args.get("path") or args.get("file_path") or ""
        if not isinstance(path_arg, str) or not path_arg:
            continue
        if str(Path(_resolve_path(path_arg, cwd)).resolve()) == resolved:
            stale_call_ids.add(call_id)
    if stale_call_ids:
        state["_tool_result_context_pinned_call_ids"] = [
            str(call_id) for call_id in pinned if str(call_id) not in stale_call_ids
        ]
        auto_pinned = state.get("_auto_pinned_tool_result_call_ids")
        if isinstance(auto_pinned, list):
            state["_auto_pinned_tool_result_call_ids"] = [
                str(call_id) for call_id in auto_pinned if str(call_id) not in stale_call_ids
            ]


def _str_replace_edits(
    old_str: str | None,
    new_str: str | None,
    edits: list[dict[str, Any]] | None,
) -> list[tuple[str, str]] | str:
    if edits is None:
        if old_str is None or new_str is None:
            return "ERROR: str_replace requires old_str/new_str or edits."
        if old_str == "":
            return "ERROR: str_replace old_str must be non-empty."
        if old_str == new_str:
            return "ERROR: str_replace old_str and new_str are identical; no edit was applied."
        return [(old_str, new_str)]
    if old_str == "":
        old_str = None
    if new_str == "":
        new_str = None
    if old_str is not None or new_str is not None:
        if len(edits) == 1:
            edit = edits[0] or {}
            edit_old = edit["old_str"] if "old_str" in edit else edit.get("old_string")
            edit_new = edit["new_str"] if "new_str" in edit else edit.get("new_string")
            if old_str == edit_old and new_str == edit_new:
                old_str = None
                new_str = None
        if old_str is not None or new_str is not None:
            return "ERROR: str_replace accepts either old_str/new_str or edits, not both."
    if not edits:
        return "ERROR: str_replace edits must be a non-empty array."
    normalized = []
    for i, edit in enumerate(edits, start=1):
        old = edit["old_str"] if "old_str" in edit else edit.get("old_string")
        new = edit["new_str"] if "new_str" in edit else edit.get("new_string")
        if old is None or new is None:
            return f"ERROR: str_replace edits[{i}] requires old_str/new_str."
        if old == "":
            return f"ERROR: str_replace edits[{i}] old_str must be non-empty."
        if old == new:
            return (
                f"ERROR: str_replace edits[{i}] old_str and new_str are identical; "
                "no edit was applied."
            )
        normalized.append((old, new))
    return normalized


def _match_line_numbers(content: str, needle: str, *, limit: int = 6) -> str:
    """Line numbers of each `needle` occurrence, so an ambiguous anchor is fixable in place.

    Without this the model can only re-read the whole file and guess again
    (in one session's turn 3: eight consecutive
    batch failures on the same duplicate anchor, ~21 iterations, zero writes).
    Line numbers are cheap and cannot be used as a free file read.
    """
    lines: list[int] = []
    start = 0
    while len(lines) < limit:
        found = content.find(needle, start)
        if found < 0:
            break
        lines.append(content.count("\n", 0, found) + 1)
        start = found + 1
    rendered = ", ".join(str(n) for n in lines)
    return f"{rendered}, …" if len(lines) == limit else rendered


def _newline_style(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    if crlf == 0 and lf == 0 and cr == 0:
        return "none"
    if crlf > 0 and lf == 0 and cr == 0:
        return "crlf"
    if lf > 0 and crlf == 0 and cr == 0:
        return "lf"
    if cr > 0 and crlf == 0 and lf == 0:
        return "cr"
    return "mixed"


def _to_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _from_lf(text: str, style: str) -> str:
    if style == "crlf":
        return text.replace("\n", "\r\n")
    if style == "cr":
        return text.replace("\n", "\r")
    return text


def _align_text_newlines(text: str, style: str) -> str:
    """Rewrite `text` to the file's newline style; no-op for mixed/absent styles."""
    if style not in {"lf", "crlf", "cr"}:
        return text
    return _from_lf(_to_lf(text), style)


def _str_replace_failure_brief(
    path: str,
    error_line: str,
    *,
    content: str | None = None,
    old_str: str | None = None,
) -> str:
    """Brief str_replace failure body plus newline packet.

    Cursor's MultiFileBulkStrReplace failure is "string not found" — no fuzzy context,
    no file dump, no directive that the model can use as a bypass. Composer
    self-corrects: failure → re-read → retry.

    TARS-side history: the original failure
    body had a misleading "context near expected location" block that
    triggered variant retries. Embedding the full file made failure a free
    read. Keep the body Cursor-brief: error + compact conflict facts
    (size/newline style) without dumping file content.
    """
    extras: list[str] = []
    if content is not None:
        extras.append(
            f"conflict: file_chars={len(content)} "
            f"file_lines={_line_count(content)} "
            f"file_newlines={_newline_style(content)}"
        )
    if old_str is not None:
        extras.append(
            f"old_str_chars={len(old_str)} old_str_newlines={_newline_style(old_str)}"
        )
        if content is not None:
            file_style = _newline_style(content)
            old_style = _newline_style(old_str)
            if (
                file_style != old_style
                and file_style in {"lf", "crlf", "cr"}
                and old_style in {"lf", "crlf", "cr", "mixed"}
            ):
                extras.append(
                    f"newline mismatch: file is {file_style}, old_str is {old_style}. "
                    "Retry using the file's newline bytes in old_str/new_str."
                )
    packet = ("\n" + "\n".join(extras)) if extras else ""
    return (
        f"{error_line}{packet}\n"
        f"If your view of {path} may be stale, read_file it before retrying. "
        f"Do not retry str_replace with a guessed variant of old_str."
    )


def _exec_delete_file(path: str, cwd: str, state: dict[str, Any] | None = None) -> str:
    from tars.agentic.workspace.file_edit_state import lock_edit_paths

    with lock_edit_paths([_resolve_path(path, cwd)]):
        return _delete_file_content(path, cwd, state)


def _delete_file_content(path: str, cwd: str, state: dict[str, Any] | None) -> str:
    """Delete a single file. Uses IDE-local `fs.unlink` semantics with a
    fail-graceful return shape. Refuses directories (use bash for recursive
    removes). The change is recorded in `_file_changes` with the original
    content snapshotted to a tmp path so the IDE inline-diff and undo flow
    work the same as for `str_replace` / `write_file`.
    """
    resolved = _resolve_path(path, cwd)
    p = Path(resolved)
    if not p.exists():
        return f"ERROR: File not found: {path}. Nothing to delete."
    if p.is_dir():
        return (
            f"ERROR: {path} is a directory. delete_file deletes files only — "
            "use bash 'rm -rf' for directories (after confirming with the user)."
        )
    edit_block = _modularity_guard_deferred_edit_block(str(p.resolve()), state)
    if edit_block:
        return edit_block
    from tars.agentic.workspace.file_edit_state import read_snapshot, require_unchanged

    snapshot = read_snapshot(p, binary=True)
    with tempfile.NamedTemporaryFile(
        prefix="tars_orig_", suffix=p.suffix, delete=False, mode="wb",
    ) as original:
        original.write(snapshot.content)
        orig_temp_path = original.name
    require_unchanged(snapshot)
    p.unlink()
    _invalidate_read_cache(str(p.resolve()), state, revision_changed=True)

    if state is not None:
        changes = state.setdefault("_file_changes", [])
        changes.append({"path": resolved, "original": orig_temp_path, "action": "delete"})

    return f"Deleted {path}"
