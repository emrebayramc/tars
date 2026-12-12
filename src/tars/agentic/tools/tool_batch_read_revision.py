"""Capture the file revision visible when a batch Read is dispatched."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tars.agentic.workspace.read_dedup import path_revision
from tars.runtime_context import turn_scratch

_PATH_SCOPED_MUTATIONS = {"Write", "MultiFileBulkStrReplace", "Delete"}


def capture_mutation_paths(batch, cwd: str, state: dict[str, Any]) -> None:
    from tars.agentic.workspace.file_safety import _resolve_path

    for call_id, name, args in batch:
        if name not in _PATH_SCOPED_MUTATIONS:
            continue
        files = args.get("files") if name == "MultiFileBulkStrReplace" else [args]
        if not isinstance(files, list) or not files:
            continue
        paths = [
            file.get("path") or file.get("file_path") for file in files if isinstance(file, dict)
        ]
        if len(paths) != len(files) or not all(isinstance(path, str) and path for path in paths):
            continue
        targets = set()
        for path in paths:
            target = Path(_resolve_path(path, cwd))
            # An edit can remove the symlink that establishes the resolved path.
            targets.update((str(target.absolute()), str(target.resolve())))
        turn_scratch(state).setdefault("_mutation_paths_by_call", {})[str(call_id)] = sorted(targets)


def capture_read_revision(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
) -> None:
    if fn_name != "Read" or state is None:
        return
    path_arg = fn_args.get("path") or fn_args.get("file_path") or ""
    if not path_arg:
        return
    from tars.agentic.workspace.file_safety import _resolve_path

    resolved = str(Path(_resolve_path(path_arg, cwd)).resolve())
    state.setdefault("_read_revisions_by_tool_call", {})[str(tc_id)] = path_revision(
        state, resolved
    )
    if (state.get("_tool_result_queue") is None and not state.get("_remote_execution_required")
            and Path(resolved).is_file()):
        turn_scratch(state).setdefault("_local_file_reads_by_call", {})[str(tc_id)] = resolved
