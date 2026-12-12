from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any


def read_signature_from_args(
    args: dict[str, Any],
    cwd: str,
) -> tuple[str, int, int | None] | None:


    import tars.agentic.workspace.file_safety as _file_safety
    import tars.agentic.workspace.tool_file_ops as _tool_file_ops
    path_arg = args.get("path") or args.get("file_path") or ""
    if not isinstance(path_arg, str) or not path_arg:
        return None
    try:
        resolved = str(Path(_file_safety._resolve_path(path_arg, cwd)).resolve())
    except (OSError, ValueError):
        return None
    start = max(1, args.get("start_line") or 1)
    end = args.get("end_line") or _tool_file_ops._DEFAULT_READ_MAX_LINES
    return resolved, start, end


def read_signature_from_chain_entry(
    entry: dict[str, Any],
    cwd: str,
) -> tuple[str, int, int | None] | None:
    if entry.get("name") != "Read":
        return None
    try:
        args = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(args, dict):
        return None
    return read_signature_from_args(args, cwd)


def path_signature_from_chain_entry(entry: dict[str, Any], cwd: str) -> str | None:


    import tars.agentic.workspace.file_safety as _file_safety
    try:
        args = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(args, dict):
        return None
    path_arg = args.get("path") or args.get("file_path") or ""
    if not isinstance(path_arg, str) or not path_arg:
        return None
    try:
        return str(Path(_file_safety._resolve_path(path_arg, cwd)).resolve())
    except (OSError, ValueError):
        return None


def latest_mutation_indexes_by_path(chain: list[dict[str, Any]], cwd: str) -> dict[str, int]:


    import tars.agentic.evidence.action_log as _action_log
    latest: dict[str, int] = {}
    for index, entry in enumerate(chain):
        if str(entry.get("name") or "") not in _action_log._FILE_MUTATION_TOOL_NAMES:
            continue
        resolved = path_signature_from_chain_entry(entry, cwd)
        if resolved:
            latest[resolved] = index
    return latest


def entry_has_successful_output(entry: dict[str, Any]) -> bool:


    import tars.agentic.workspace.tool_file_ops as _tool_file_ops
    output = str(entry.get("output") or "")
    return bool(output) and _tool_file_ops._read_result_indicates_success(output)


def protected_hot_read_call_ids(chain: list[dict[str, Any]], cwd: str) -> set[str]:
    """Latest call_id for every path read 2+ times this turn whose latest body is small."""
    import tars.agentic.evidence.action_log as _action_log


    counts: Counter[str] = Counter()
    latest: dict[str, dict[str, Any]] = {}
    for entry in chain:
        call_id = entry.get("call_id")
        if not call_id or not entry_has_successful_output(entry):
            continue
        sig = read_signature_from_chain_entry(entry, cwd)
        if sig is None:
            continue
        resolved, _start, _end = sig
        counts[resolved] += 1
        latest[resolved] = entry
    protected: set[str] = set()
    for resolved, count in counts.items():
        if count <= 1:
            continue
        entry = latest[resolved]
        cost = len(entry.get("output") or "") + len(entry.get("arguments_json") or "")
        if cost <= _action_log._HOT_READ_KEEP_MAX_BYTES:
            protected.add(str(entry["call_id"]))
    return protected
