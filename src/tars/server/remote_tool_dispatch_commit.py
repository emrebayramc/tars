"""Serialize remote dispatch with its recovery journal write."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

_MISSING = object()
_OUTBOX_KEYS = (
    "_tool_outbox_turn_id", "_tool_outbox_dispatched_at", "_tool_outbox_first_result_at",
)


def session_save_lock(session_id: str) -> Any:
    from tars.server.session_store import session_save_lock as get_lock

    return get_lock(session_id)


def record_outbox_dispatch(
    state: dict[str, Any],
    batch_payload: list[dict[str, Any]],
    *,
    turn_id: int | None,
    deadline_s: float,
    original_name_by_call_id: dict[str, str] | None = None,
    original_args_by_call_id: dict[str, dict[str, Any]] | None = None,
) -> None:
    from tars.agentic.objective.objective_result_fence import receipt_owner
    from tars.server.remote_tool_inbox import (
        _record_outbox_dispatch_uncommitted,
        require_remote_tool_dispatch,
    )

    owner = receipt_owner(state)
    session_id = str(
        owner.get("_remote_inbox_session_id") or owner.get("session_id") or owner.get("id") or ""
    )
    call_ids = {
        call.get("call_id") for call in batch_payload
        if isinstance(call, dict) and isinstance(call.get("call_id"), str)
    }
    turn_key = str(turn_id) if turn_id is not None else "unknown"
    with session_save_lock(session_id):
        require_remote_tool_dispatch(owner)
        origins = owner.get("_objective_result_origins")
        previous_origins = {
            call_id: deepcopy(origins[call_id]) if isinstance(origins, dict)
            and call_id in origins else _MISSING
            for call_id in call_ids
        }
        telemetry = owner.get("_remote_tool_execution_by_turn")
        previous_turn = (
            deepcopy(telemetry[turn_key]) if isinstance(telemetry, dict)
            and turn_key in telemetry else _MISSING
        )
        previous_outbox = {key: owner.get(key, _MISSING) for key in _OUTBOX_KEYS}
        try:
            _record_outbox_dispatch_uncommitted(
                state, batch_payload, turn_id=turn_id, deadline_s=deadline_s,
                original_name_by_call_id=original_name_by_call_id,
                original_args_by_call_id=original_args_by_call_id,
            )
        except BaseException:
            current_origins = owner.get("_objective_result_origins")
            if isinstance(current_origins, dict):
                for call_id, previous in previous_origins.items():
                    if previous is _MISSING:
                        current_origins.pop(call_id, None)
                    else:
                        current_origins[call_id] = previous
                if not current_origins and not isinstance(origins, dict):
                    owner.pop("_objective_result_origins", None)
            current_telemetry = owner.get("_remote_tool_execution_by_turn")
            if isinstance(current_telemetry, dict):
                if previous_turn is _MISSING:
                    current_telemetry.pop(turn_key, None)
                else:
                    current_telemetry[turn_key] = previous_turn
                if not current_telemetry and not isinstance(telemetry, dict):
                    owner.pop("_remote_tool_execution_by_turn", None)
            for key, previous in previous_outbox.items():
                if previous is _MISSING:
                    owner.pop(key, None)
                else:
                    owner[key] = previous
            raise
