from __future__ import annotations

import hashlib
import json
from typing import Any


def remote_tool_args_digest(args: dict[str, Any]) -> str:
    encoded = json.dumps(args, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _unresolved_execution(call: Any) -> bool:
    return (isinstance(call, dict) and call.get("completion_callback_at") is None
            and call.get("status") != "not_executed"
            and not call.get("retry_call_id"))


def uncertain_remote_tool_calls(
    state: dict[str, Any], name: str, args: dict[str, Any]
) -> list[str]:
    by_turn = state.get("_remote_tool_execution_by_turn")
    if not isinstance(by_turn, dict):
        return []
    digest = remote_tool_args_digest(args)
    matching = []
    for turn in reversed(list(by_turn.values())):
        calls = turn.get("calls") if isinstance(turn, dict) else None
        if not isinstance(calls, dict):
            continue
        for call_id, call in calls.items():
            if (_unresolved_execution(call)
                    and call.get("name") == name and call.get("args_digest") == digest):
                matching.append(str(call_id))
    return matching


def authorize_uncertain_remote_retry(
    state: dict[str, Any], name: str, args: dict[str, Any]
) -> bool:
    """Repeat an uncertain remote call only from an exact, user-approved batch."""
    by_turn = state.get("_remote_tool_execution_by_turn")
    current_turn_id = state.get("_current_turn_id")
    if (not state.get("_executing_approved_pending_batch")
            or not isinstance(by_turn, dict) or not isinstance(current_turn_id, int)):
        return False
    digest = remote_tool_args_digest(args)
    current_calls = (by_turn.get(str(current_turn_id)) or {}).get("calls") or {}
    if any(
        _unresolved_execution(call)
        and call.get("name") == name and call.get("args_digest") == digest
        for call in current_calls.values()
    ):
        return False
    return any(
        _unresolved_execution(call)
        and call.get("name") == name and call.get("args_digest") == digest
        for turn_id, turn in by_turn.items()
        if str(turn_id) != str(current_turn_id) and isinstance(turn, dict)
        for call in (turn.get("calls") or {}).values()
    )


def record_authorized_remote_retry(
    state: dict[str, Any], name: str, args: dict[str, Any], new_call_id: str
) -> None:
    by_turn = state["_remote_tool_execution_by_turn"]
    current_turn_id = state["_current_turn_id"]
    digest = remote_tool_args_digest(args)
    dispatched = by_turn[str(current_turn_id)]["calls"][new_call_id]
    if dispatched.get("name") != name or dispatched.get("args_digest") != digest:
        raise ValueError("authorized retry must match the dispatched operation")
    for turn_id, turn in by_turn.items():
        if str(turn_id) == str(current_turn_id) or not isinstance(turn, dict):
            continue
        for call in (turn.get("calls") or {}).values():
            if (_unresolved_execution(call)
                    and call.get("name") == name and call.get("args_digest") == digest):
                call["status"] = "retry_authorized"
                call["retry_authorized_turn_id"] = current_turn_id
                call["retry_call_id"] = new_call_id
