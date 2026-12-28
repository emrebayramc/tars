"""Tell a resumed turn which of its own local calls were cut off by a restart."""
from __future__ import annotations

from copy import deepcopy

STARTED_LOCAL_CALLS = "_started_local_calls"

_UNKNOWN_OUTCOME = (
    "ERROR: TARS closed while this was running, so its result is unknown. It may have finished "
    "or stopped partway. Check the current state before you run it again. If you "
    "cannot check and repeating it could do harm, ask the user first."
)


def note_started_calls(state, batch) -> bool:
    """Remember calls that can change something before they start. Remote calls have their own outbox."""
    from tars.agentic.tools.remote_tool_recovery import _dispatch_iteration
    from tars.agentic.tools.tool_mutation import tool_can_mutate
    from tars.remote_execution_capabilities import remote_tools_for_state

    calls = [
        {"call_id": call_id, "name": name, "args": deepcopy(args)}
        for call_id, name, args in batch if tool_can_mutate(name, args)
    ] if remote_tools_for_state(state) is None else []
    if not calls:
        state.pop(STARTED_LOCAL_CALLS, None)
        return False
    state[STARTED_LOCAL_CALLS] = {
        "turn_uid": state.get("_current_turn_uid"), "iteration": _dispatch_iteration(state), "calls": calls,
    }
    return True


def record_interrupted_calls(state, user_text) -> None:
    """Give calls that started but never returned an unknown outcome, so the model does not repeat them blindly."""
    from tars.agentic.objective.objective_result_fence import record_tool_evidence_and_checkpoint

    started = state.pop(STARTED_LOCAL_CALLS, None)
    if not started or started["turn_uid"] != state.get("_current_turn_uid"):
        return
    recorded = {
        entry.get("call_id")
        for entry in (state.get("_tool_evidence_by_turn") or {}).get(str(state.get("_current_turn_id"))) or []
    }
    calls = [call for call in started["calls"] if call["call_id"] not in recorded]
    if not calls:
        return
    record_tool_evidence_and_checkpoint(
        state, iteration=started["iteration"],
        batch=[(call["call_id"], call["name"], call["args"]) for call in calls],
        tool_results=[{
            "role": "tool", "tool_call_id": call["call_id"], "content": _UNKNOWN_OUTCOME,
            "is_error": True, "execution_status": "unknown",
        } for call in calls],
        user_text=user_text, recovered=True,
    )
