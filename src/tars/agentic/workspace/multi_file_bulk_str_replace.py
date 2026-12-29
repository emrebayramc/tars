from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from tars.agentic.workspace.file_edit_state import (
    FileSnapshot,
    lock_edit_paths,
    read_snapshot,
    replace_snapshot,
    require_unchanged,
)
from tars.agentic.workspace.file_safety import (
    _large_file_growth_block,
    _large_file_growth_notice,
    _modularity_guard_deferred_edit_block,
    _resolve_path,
)
from tars.agentic.workspace.tool_file_mutations import (
    _align_text_newlines,
    _invalidate_read_cache,
    _match_line_numbers,
    _newline_style,
    _str_replace_edits,
    _str_replace_failure_brief,
)


def _request_errors(files: list[dict[str, Any]], cwd: str) -> str | None:
    """Check the whole request shape before content checks or file staging."""
    errors = []
    seen: dict[Path, int] = {}
    for index, file in enumerate(files, start=1):
        if not isinstance(file, dict):
            errors.append(f"files[{index}] must be an object")
            continue
        value = file.get("path")
        if not isinstance(value, str) or not value:
            errors.append(f"files[{index}] requires an existing file path")
            continue
        path = Path(_resolve_path(value, cwd))
        if path in seen:
            errors.append(f"files contains duplicate path {value}; combine files[{seen[path]}] "
                          f"and files[{index}] edits explicitly into one entry")
        seen[path] = index
        if not path.is_file():
            errors.append(f"File not found: {path}; files[{index}] must use the actual "
                          "path from Read evidence, not a placeholder")
        edits = file.get("edits")
        if not isinstance(edits, list) or not edits:
            errors.append(f"files[{index}].edits must be a non-empty array")
        elif any(not isinstance(edit, dict) or not isinstance(edit.get("old_str"), str)
                 or not isinstance(edit.get("new_str"), str) for edit in edits):
            errors.append(f"files[{index}].edits requires string old_str/new_str pairs")
    if not errors:
        return None
    return ("ERROR: " + "\n".join(errors) + "\nNo files were written.\n"
            "edit_failure_kind=request; correct all listed request errors. "
            "Existing Read evidence is unchanged; do not reread files merely to regroup edits.")


def _stage_file(
    file: dict[str, Any], index: int, cwd: str, state: dict[str, Any] | None
) -> tuple[FileSnapshot, str, list[tuple[str, str, int, int]], str | None] | str:
    path_value = file.get("path")
    if not isinstance(path_value, str) or not path_value:
        return f"ERROR: files[{index}] requires path. No files were written."
    edits_value = file.get("edits")
    if not isinstance(edits_value, list) or not edits_value:
        return f"ERROR: files[{index}].edits must be a non-empty array. No files were written."
    path = Path(_resolve_path(path_value, cwd))
    if not path.is_file():
        return f"ERROR: File not found: {path}. No files were written."
    guard_block = _modularity_guard_deferred_edit_block(str(path.resolve()), state)
    if guard_block:
        return f"{guard_block} No files were written."
    edits = _str_replace_edits(None, None, edits_value)
    if isinstance(edits, str):
        return (
            f"{edits} No files were written.\n"
            f"edit_failure_kind=request; files[{index}].path={path}\n"
            "Correct the indicated edit in this file's batch; remove identical old/new "
            "entries. Existing Read evidence is unchanged by this rejection."
        )

    snapshot = read_snapshot(path)
    before = snapshot.content
    after = before
    applied: list[tuple[str, str, int, int]] = []
    failures: list[str] = []
    style = _newline_style(before)
    for edit_index, (old, new) in enumerate(edits, start=1):
        match_old = old
        count = after.count(match_old)
        if count == 0:
            aligned_old = _align_text_newlines(match_old, style)
            if aligned_old != match_old:
                match_old = aligned_old
                count = after.count(match_old)
        if count != 1:
            reason = (
                f"ERROR: files[{index}].edits[{edit_index}] old_str not found in {path}."
                if count == 0
                else (
                    f"ERROR: files[{index}].edits[{edit_index}] old_str found "
                    f"{count} times in {path} at lines "
                    f"{_match_line_numbers(after, match_old)}. Add surrounding context "
                    "to target exactly one."
                )
            )
            failure = _str_replace_failure_brief(
                path_value, reason, content=after, old_str=old
            )
            if count == 0 and "\\\\" in old and after.count(old.replace("\\\\", "\\")) == 1:
                failure += (
                    "\nedit_failure_kind=request; old_str contains doubled literal backslashes "
                    "where the file contains single backslashes. Copy file text exactly and "
                    "JSON-encode once; no unescaping or replacement was applied."
                )
            failures.append(failure)
            break
        match_new = _align_text_newlines(new, style)
        start = after.index(match_old)
        start_line = after[:start].count("\n") + 1
        after = after.replace(match_old, match_new, 1)
        end_line = start_line + len(match_new.splitlines()) - 1
        applied.append((match_old, match_new, start_line, end_line))

    if failures:
        return "\n".join(failures) + "\nNo files were written."

    large_block = _large_file_growth_block(path_value, before, after, state)
    if large_block:
        return f"{large_block} No files were written."
    return snapshot, after, applied, _large_file_growth_notice(path_value, before, after)


def _submitted_anchor_hint(files: list[dict[str, Any]], index: int, failure: str) -> str:
    """Expose cross-file anchor duplication without relocating or applying an edit."""
    failed = files[index - 1]
    hints = []
    for edit_index, edit in enumerate(failed.get("edits", []), start=1):
        if f"files[{index}].edits[{edit_index}] old_str not found" not in failure:
            continue
        old = edit.get("old_str")
        if not isinstance(old, str) or not old:
            continue
        for other_index, other in enumerate(files, start=1):
            if other_index == index or not isinstance(other, dict):
                continue
            if any(e.get("old_str") == old for e in other.get("edits", []) if isinstance(e, dict)):
                hints.append(
                    f"files[{index}].edits[{edit_index}] uses the same anchor as "
                    f"files[{other_index}] ({other.get('path')}). Verify file assignment; "
                    "do not copy an edit into a file that lacks its anchor."
                )
    return "\n" + "\n".join(hints) if hints else ""


def _exec_multi_file_bulk_str_replace(
    files: list[dict[str, Any]], cwd: str, state: dict[str, Any] | None = None
) -> str:
    if not isinstance(files, list) or not files:
        return "ERROR: files must be a non-empty array."

    request_error = _request_errors(files, cwd)
    if request_error:
        return request_error
    with lock_edit_paths([_resolve_path(file["path"], cwd) for file in files]):
        return _apply_bulk_edits(files, cwd, state)


def _apply_bulk_edits(files, cwd, state):
    staged = []
    seen: set[Path] = set()
    failures: list[str] = []
    for index, file in enumerate(files, start=1):
        if not isinstance(file, dict):
            failures.append(f"ERROR: files[{index}] must be an object.")
            continue
        result = _stage_file(file, index, cwd, state)
        if isinstance(result, str):
            result = result.replace(" No files were written.", "").replace(
                "\nNo files were written.", ""
            ).rstrip()
            if "old_str not found" in result:
                result += _submitted_anchor_hint(files, index, result)
            failures.append(result)
            continue
        if result[0].path in seen:
            failures.append(f"ERROR: files contains duplicate path {file['path']}.")
            continue
        seen.add(result[0].path)
        staged.append(result)
    if failures:
        return "\n".join(failures) + "\nNo files were written."

    applied: list[tuple[FileSnapshot, FileSnapshot]] = []
    try:
        for snapshot, _, _, _ in staged:
            require_unchanged(snapshot)
        for snapshot, after, _, _ in staged:
            written = replace_snapshot(snapshot, after)
            applied.append((snapshot, written))
            _invalidate_read_cache(str(snapshot.path.resolve()), state, revision_changed=True)
    except (OSError, UnicodeError) as exc:
        restore_errors: list[str] = []
        for original, written in reversed(applied):
            try:
                replace_snapshot(written, original.content)
            except OSError as restore_exc:
                restore_errors.append(f"{original.path}: {restore_exc}")
            finally:
                _invalidate_read_cache(str(original.path.resolve()), state, revision_changed=True)
        detail = f"ERROR: MultiFileBulkStrReplace aborted: {exc}."
        if restore_errors:
            return detail + f" Rollback incomplete; changed files preserved: {'; '.join(restore_errors)}."
        return detail + (" All TARS edits were restored." if applied else " No files were written.")

    results: list[str] = []
    for snapshot, after, edits, notice in staged:
        path, before = snapshot.path, snapshot.content
        original = tempfile.NamedTemporaryFile(
            prefix="tars_orig_",
            suffix=path.suffix,
            delete=False,
            mode="w",
            encoding=snapshot.encoding,
            newline="",
        )
        original.write(before)
        original.close()
        if state is not None:
            changes = state.setdefault("_file_changes", [])
            for old, new, start_line, end_line in edits:
                changes.append(
                    {
                        "path": str(path),
                        "original": original.name,
                        "action": "edit",
                        "old_str": old,
                        "new_str": new,
                        "startLine": start_line,
                        "endLine": end_line,
                    }
                )
        summary = f"Applied {len(edits)} replacement{'s' if len(edits) != 1 else ''} in {path}"
        results.append(f"{summary}\n\n{notice}" if notice else summary)
    return "\n".join(results)
