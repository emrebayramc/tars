"""Outstanding execution that can still depend on a task checkout."""
from __future__ import annotations

from pathlib import PurePath


def unresolved_workspace_calls(state, path):
    """A worker exiting does not establish that a remote command has stopped."""
    origins = state.get("_objective_result_origins") or {}
    unresolved = []
    for turn in (state.get("_remote_tool_execution_by_turn") or {}).values():
        for call_id, call in (turn.get("calls") or {}).items():
            arguments = (origins.get(call_id) or {}).get("arguments") or {}
            cwd = arguments.get("_execution_cwd")
            if (isinstance(cwd, str) and PurePath(cwd).is_relative_to(PurePath(path))
                    and call.get("completion_callback_at") is None):
                unresolved.append(call_id)
    return unresolved
