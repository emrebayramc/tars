"""Keep terminal publication failures attributable without replaying model controls."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.runtime_context import turn_scratch


def stage_terminal_response(state, content, output, response_id):
    from tars.agentic.turn.run_loop_helpers import (
        response_function_call_records,
        response_message_records,
    )

    source = {
        "turn_uid": state.get("_current_turn_uid"),
        "content_sha256": sha256(content.encode()).hexdigest(),
        "response_id": response_id,
        "messages": response_message_records(output or []),
        "function_calls": response_function_call_records(output or []),
    }
    turn_scratch(state)["_terminal_response_source"] = source
    if source["function_calls"]:
        for turn in reversed(state.get("turns") or []):
            if (turn.get("turn_uid") == source["turn_uid"]
                    and turn.get("turn_id") == state.get("_current_turn_id")):
                turn.setdefault("extras", {})["terminal_control_response"] = source
                break


def record_terminal_failure(state, content, error, stage):
    uid, turn_id = state.get("_current_turn_uid"), state.get("_current_turn_id")
    digest = sha256(content.encode()).hexdigest()
    failure = {
        "turn_uid": uid, "stage": stage,
        "error_type": type(error).__name__, "error_detail": str(error),
        "content": content, "content_sha256": digest,
    }
    source = turn_scratch(state).pop("_terminal_response_source", None)
    if (isinstance(source, dict) and source.get("turn_uid") == uid
            and source.get("content_sha256") == digest):
        failure.update(
            response_id=source["response_id"], messages=source["messages"],
            function_calls=source["function_calls"],
        )
    for turn in reversed(state.get("turns") or []):
        if turn.get("turn_uid") == uid and turn.get("turn_id") == turn_id:
            turn.setdefault("extras", {})["terminal_failure"] = failure
            break


def previous_terminal_failure_context(state):
    previous = next((
        turn for turn in reversed(state.get("turns") or [])
        if turn.get("turn_uid") != state.get("_current_turn_uid")
    ), None)
    failure = (previous.get("extras") or {}).get("terminal_failure") if previous else None
    if not isinstance(failure, dict) or failure.get("turn_uid") != previous.get("turn_uid"):
        return ""
    summary = {key: failure.get(key) for key in (
        "turn_uid", "stage", "error_type", "error_detail", "content_sha256",
    )}
    return (
        "Previous-turn harness diagnostic, not a new task or proof of task failure. "
        "The model's response was preserved, but completion of its terminal controls "
        "was not confirmed. Use the current request and committed state; do not infer that a "
        "missing recommendation was forgotten or repeat external work to repair metadata.\n"
        + json.dumps(summary, ensure_ascii=False).replace("<", "\\u003c")
    )
