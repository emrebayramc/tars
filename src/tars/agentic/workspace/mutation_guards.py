from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tars.modularity_guard import decision_for_path

_REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX = "BLOCKED: TARS_MODULARITY_GUARD_REQUIRED: "
_REMOTE_MODULARITY_GUARD_REQUIRED_WITH_PATH = re.compile(
    rf"^{re.escape(_REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX)}"
    r"(?P<lines>\d+): (?P<path>.+?)(?: No files were written\.)?$"
)
_FILE_MUTATIONS = frozenset({"MultiFileBulkStrReplace", "Write", "Delete"})


def _mutation_path_args(fn_name: str, fn_args: dict[str, Any]) -> list[str]:
    if fn_name == "MultiFileBulkStrReplace":
        files = fn_args.get("files")
        if not isinstance(files, list):
            return []
        return [
            path
            for file in files
            if isinstance(file, dict)
            for path in [file.get("path") or file.get("file_path")]
            if isinstance(path, str) and path
        ]
    path = fn_args.get("path") or fn_args.get("file_path")
    return [path] if isinstance(path, str) and path else []


def _remote_modularity_guard_edit_block(

    fn_name: str,
    fn_args: dict[str, Any],
    content: str,
    cwd: str,
    state: dict[str, Any] | None,
) -> str | None:
    import tars.agentic.workspace.file_safety as _file_safety
    if (
        fn_name not in _FILE_MUTATIONS
        or not content.startswith(_REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX)
    ):
        return None
    match = _REMOTE_MODULARITY_GUARD_REQUIRED_WITH_PATH.match(content)
    if match:
        line_count = match.group("lines")
        blocked_path = match.group("path")
    else:
        line_count = content.removeprefix(_REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX).strip()
        blocked_path = ""
    try:
        total_lines = int(line_count)
    except ValueError:
        return "BLOCKED: remote modularity-guard preflight returned an invalid line count."
    paths = _mutation_path_args(fn_name, fn_args)
    if not paths:
        return "BLOCKED: remote modularity-guard preflight did not identify an edit path."
    if blocked_path:
        resolved = str(Path(_file_safety._resolve_path(blocked_path, cwd)).resolve())
        requested = {
            str(Path(_file_safety._resolve_path(path, cwd)).resolve()) for path in paths
        }
        if resolved not in requested:
            return "BLOCKED: remote modularity-guard preflight identified an unknown edit path."
    else:
        resolved = str(Path(_file_safety._resolve_path(paths[0], cwd)).resolve())
    _file_safety._modularity_guard_edit_question_for_line_count(resolved, total_lines, state)
    return None


def _remote_edit_args_with_modularity_guard_authorization(

    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
) -> dict[str, Any]:
    import tars.agentic.workspace.file_safety as _file_safety
    import tars.modularity_guard as _dep_modularity_guard
    clean_args = {key: value for key, value in fn_args.items() if key not in {
        "_tars_modularity_guard_authorized", "_tars_modularity_guard_authorized_paths",
        "_tars_modularity_guard_suppressed",
    }}
    if fn_name not in _FILE_MUTATIONS or state is None:
        return clean_args
    paths = _mutation_path_args(fn_name, clean_args)
    resolved = [str(Path(_file_safety._resolve_path(path, cwd)).resolve()) for path in paths]
    if not resolved:
        return clean_args
    if _dep_modularity_guard.modularity_guard_suppressed(state):
        return {
            **clean_args,
            "_tars_modularity_guard_authorized": True,
            "_tars_modularity_guard_suppressed": True,
        }
    approved_paths = [path for path in resolved if decision_for_path(state, path)]
    if not approved_paths:
        return clean_args
    if len(approved_paths) == len(resolved):
        return {**clean_args, "_tars_modularity_guard_authorized": True}
    return {**clean_args, "_tars_modularity_guard_authorized_paths": approved_paths}


def _modularity_guard_edit_block(
     fn_name: str, fn_args: dict[str, Any], cwd: str, state: dict[str, Any] | None,
) -> str:
    import tars.agentic.workspace.file_safety as _file_safety
    if fn_name not in _FILE_MUTATIONS:
        return ""
    paths = _mutation_path_args(fn_name, fn_args)
    if not paths:
        return ""
    for path in paths:
        resolved = str(Path(_file_safety._resolve_path(path, cwd)).resolve())
        if blocked := _file_safety._modularity_guard_deferred_edit_block(resolved, state):
            return blocked
        _file_safety._modularity_guard_edit_question(resolved, state)
    return ""
