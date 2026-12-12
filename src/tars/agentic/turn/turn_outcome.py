"""Small source-linked execution events, separate from turn closure and task success."""
from __future__ import annotations

from datetime import UTC, datetime

_FIELDS = frozenset({
    "status", "iteration", "call_id", "model", "reasoning_effort",
    "root_id", "node_id", "error_type", "error_detail",
    "delivery_stage", "evidence_id", "criterion_id",
})


def record_execution_event(state, phase, **fields):
    uid = state.get("_current_turn_uid")
    turn_id = state.get("_current_turn_id")
    if not isinstance(uid, str) or not uid:
        return
    event = {
        "phase": phase, "turn_uid": uid,
        "source": "primary_agent" if phase in {"working", "terminal"} else "runtime",
        "timestamp": datetime.now(UTC).isoformat(),
        **{key: value for key, value in fields.items()
           if key in _FIELDS and isinstance(value, (str, int, bool))},
    }
    events = state.setdefault("_turn_execution_events", [])
    if events and events[-1].get("turn_uid") != uid:
        events.clear()
    events.append(event)
    for entry in reversed(state.get("turns") or []):
        if entry.get("turn_id") == turn_id and entry.get("turn_uid") == uid:
            entry.setdefault("extras", {})["execution_events"] = list(events)
            if "status" in event:
                entry["extras"]["outcome"] = {
                    "status": event["status"], "source": event["source"],
                    "turn_uid": uid, "call_id": event.get("call_id", ""),
                }
            break


def recorded_outcome(state):
    uid = state.get("_current_turn_uid")
    return next((event["status"] for event in reversed(
        state.get("_turn_execution_events") or []
    ) if event.get("turn_uid") == uid and "status" in event), "unclassified")


def record_first_tool_result(state, results):
    if state is None or not results or any(
        event.get("phase") == "first_tool_result"
        and event.get("turn_uid") == state.get("_current_turn_uid")
        for event in state.get("_turn_execution_events") or []
    ):
        return
    result = next((result for result in results
                   if result.get("execution_status") != "not_executed"
                   and (state.get("_server_nonexecuted_results") or {}).get(
                       result.get("tool_call_id"),
                   ) is not result), None)
    if result is not None:
        record_execution_event(state, "first_tool_result", call_id=result["tool_call_id"])
