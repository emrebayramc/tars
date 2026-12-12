"""Commit lease changes before acknowledging remote execution ownership."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from tars.server.remote_tool_inbox import remote_tool_dispatch_allowed
from tars.server.session_store import session_save_lock


def lease_turn_allows_execution(
    state: dict[str, Any], turn_id: int | None, expected_turn: tuple[Any, Any],
) -> bool:
    return (
        turn_id is not None and state.get("_current_turn_id") == turn_id
        and (state.get("_current_turn_uid"), state.get("_turn_token")) == expected_turn
        and remote_tool_dispatch_allowed(state)
    )


def commit_remote_tool_lease_change(
    state: dict[str, Any], *, session_id: str, turn_id: int | None,
    requested_call_ids: list[str], kind: str, live: Callable[[], bool],
    change: Callable[[], tuple[dict[str, Any], list[str]]],
    expected_turn: tuple[Any, Any] | None = None,
) -> tuple[dict[str, Any], list[str]] | None:
    with session_save_lock(session_id):
        if state.get("_session_deleted") or not live():
            return None
        if expected_turn is None:
            expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        leases = state.get("_remote_tool_leases")
        previous_leases = {
            call_id: deepcopy(leases[call_id])
            for call_id in requested_call_ids
            if isinstance(leases, dict) and call_id in leases
        }
        by_turn = state.get("_remote_tool_execution_by_turn")
        telemetry = by_turn.get(str(turn_id)) if isinstance(by_turn, dict) else None
        calls = telemetry.get("calls") if isinstance(telemetry, dict) else None
        previous_calls = {
            call_id: deepcopy(calls[call_id])
            for call_id in requested_call_ids
            if isinstance(calls, dict) and call_id in calls
        }
        if not lease_turn_allows_execution(state, turn_id, expected_turn):
            return {}, list(dict.fromkeys(requested_call_ids))
        changed, rejected = change()
        if not changed:
            return changed, rejected
        journal = state.get("_session_journal")
        try:
            if callable(journal):
                journal({"kind": kind, "turn_id": turn_id, "call_ids": list(changed)})
        except BaseException:
            leases = state.get("_remote_tool_leases")
            if isinstance(leases, dict):
                for call_id in changed:
                    if call_id in previous_leases:
                        leases[call_id] = previous_leases[call_id]
                    else:
                        leases.pop(call_id, None)
                if not leases:
                    state.pop("_remote_tool_leases", None)
            if isinstance(calls, dict):
                for call_id in changed:
                    current = calls.get(call_id)
                    if not isinstance(current, dict) or current.get("status") != (
                        "execution_acknowledged"
                    ):
                        continue
                    if call_id in previous_calls:
                        calls[call_id] = previous_calls[call_id]
                    else:
                        calls.pop(call_id, None)
            raise
        # The deadline can fire while the journal holds the session lock.
        if not live() or not lease_turn_allows_execution(state, turn_id, expected_turn):
            return {}, list(dict.fromkeys((*rejected, *changed)))
        return changed, rejected
