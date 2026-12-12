"""Journal execution receipts, callback telemetry and outages before publishing."""

import time
from copy import deepcopy

from tars.agentic.tools.remote_shell_result import shell_execution_status
from tars.agentic.tools.tool_availability import record_tool_availability
from tars.execution_policy import _digest


def result_digest(result):
    """Identify the submitted outcome, independent of delivery credentials and attempt timing."""
    return _digest({key: result[key] for key in (
        "tool_call_id", "execution_identity", "content", "image_data_url", "shell_execution",
    ) if key in result})


def _turn(state, turn_id, turn_uid):
    return next((item for item in reversed(state.get("turns") or [])
                 if item.get("turn_id") == turn_id and item.get("turn_uid") == turn_uid), None)


def commit_result_observations(state, results, *, turn_id, names, record_callbacks):
    turn_uid = state.get("_current_turn_uid")
    turn = _turn(state, turn_id, turn_uid)
    extras = turn.setdefault("extras", {}) if turn is not None else None
    previous_notices = deepcopy(extras.get("tool_availability")) if extras is not None else None
    telemetry = state.get("_remote_tool_execution_by_turn") or {}
    key = str(turn_id) if turn_id is not None else "unknown"
    previous_telemetry = deepcopy(telemetry.get(key))
    previous_first_result = state.get("_tool_outbox_first_result_at")
    previous_shell_execution = deepcopy(state.get("_shell_execution_by_source_call"))
    shell_execution = {
        result["tool_call_id"]: shell_execution_status(result.get("shell_execution"))
        for result in results if names.get(result["tool_call_id"]) == "Shell"
    }
    messages = []
    try:
        state.setdefault("_tool_outbox_first_result_at", time.time())
        record_callbacks(state, results, turn_id=turn_id)
        record_tool_availability(state, names, results, messages.append, turn_id=turn_id)
        if shell_execution:
            state.setdefault("_shell_execution_by_source_call", {}).update(shell_execution)
        event = {
            "kind": "remote_results", "turn_id": turn_id, "turn_uid": turn_uid,
            "results": results, "shell_execution_by_source_call": shell_execution,
        }
        if extras is not None and extras.get("tool_availability"):
            event["tool_availability"] = deepcopy(extras["tool_availability"])
        journal = state.get("_session_journal")
        if callable(journal):
            journal(event)
    except BaseException:
        if previous_telemetry is not None:
            telemetry[key] = previous_telemetry
        else:
            telemetry.pop(key, None)
        if previous_first_result is None:
            state.pop("_tool_outbox_first_result_at", None)
        else:
            state["_tool_outbox_first_result_at"] = previous_first_result
        if previous_shell_execution is None:
            state.pop("_shell_execution_by_source_call", None)
        else:
            state["_shell_execution_by_source_call"] = previous_shell_execution
        if extras is not None:
            if previous_notices is None:
                extras.pop("tool_availability", None)
            else:
                extras["tool_availability"] = previous_notices
        raise
    return messages


def replay_result_observations(state, event):
    if not isinstance(event, dict) or event.get("kind") != "remote_results":
        return
    notices = event.get("tool_availability")
    uid = event.get("turn_uid")
    if not isinstance(uid, str) or not uid:
        return
    turn = _turn(state, event.get("turn_id"), uid)
    if turn is not None:
        if isinstance(notices, list):
            turn.setdefault("extras", {})["tool_availability"] = deepcopy(notices)
        execution = event.get("shell_execution_by_source_call") or {}
        if execution:
            state.setdefault("_shell_execution_by_source_call", {}).update({
                call_id: shell_execution_status(status)
                for call_id, status in execution.items()
            })
