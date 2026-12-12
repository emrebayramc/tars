"""Recover complete numbered workspace reads without publishing a partial source."""
from __future__ import annotations

from pathlib import Path

from tars.runtime_context import turn_scratch


def complete_workspace_read(state, cwd, path, call_id, result):
    from tars.agentic.tools.tool_result_artifacts import tool_result_artifact_path
    from tars.agentic.workspace.read_dedup import path_revision

    if result is None or result.get("objective_stale") or result.get("is_error"):
        return None, f"{path}: no accepted source read."
    observed_revision = (state.get("_read_revisions_by_tool_call") or {}).get(call_id)
    current_revision = path_revision(
        state, str((Path(state.get("working_dir") or cwd) / path).resolve()),
    )
    if observed_revision is not None and observed_revision != current_revision:
        return None, f"{path}: the source changed after this read was dispatched."
    output = str(result.get("content") or "")
    if (turn_scratch(state).get("_full_output_artifact_chars") or {}).get(call_id):
        output = Path(tool_result_artifact_path(state, cwd, call_id)).read_text(encoding="utf-8")
    lines = []
    for line in output.split("\n") if output else []:
        number, separator, text = line.partition("|")
        if not separator or not number.strip().isdigit() or int(number) != len(lines) + 1:
            return None, f"{path}: source read was incomplete: {line[:300]}"
        lines.append(text)
    return "\n".join(lines), None
