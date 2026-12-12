from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from tars.runtime_context import turn_resources


def _pending_call_summary(state: dict[str, Any]) -> list[dict[str, Any]]:
    pending = state.get("_tool_calls_pending")
    if not isinstance(pending, list):
        return []
    out: list[dict[str, Any]] = []
    for batch_index, batch in enumerate(pending):
        if not isinstance(batch, list):
            continue
        for item in batch:
            if not isinstance(item, dict):
                continue
            call_id = str(item.get("call_id") or "")
            if not call_id:
                continue
            out.append(
                {
                    "batch_index": batch_index,
                    "call_id": call_id,
                    "name": str(item.get("name") or ""),
                }
            )
    return out


def capture_restart_resume_failure(
    state: dict[str, Any],
    *,
    detail: str,
) -> None:
    """Persist enough restart-resume failure state for later diagnosis/recovery."""
    calls = _pending_call_summary(state)
    state["_restart_resume_recovery"] = {
        "status": "failed",
        "detail": detail,
        "turn_id": state.get("_current_turn_id"),
        "pending_calls": calls,
        "pending_call_count": len(calls),
        "recorded_at": datetime.now(UTC).isoformat(),
        "recovery_hint": (
            "The backend abandoned these remote callbacks rather than re-dispatching "
            "side-effecting tools. A follow-up turn should reason from the preserved "
            "tool evidence and remote execution telemetry."
        ),
    }


def capture_idle_remote_batch(state: dict[str, Any]) -> None:
    """Retain unowned call identities without claiming execution or replaying them."""
    calls = _pending_call_summary(state)
    state["_restart_resume_recovery"] = {
        "status": "idle_unowned_batch",
        "detail": "Remote calls remained pending after the turn ended; their outcome is unknown.",
        "turn_id": state.get("_current_turn_id"),
        "pending_calls": calls,
        "pending_call_count": len(calls),
        "recorded_at": datetime.now(UTC).isoformat(),
    }


def suspend_remote_tool_resume(state: dict[str, Any], *, detail: str) -> None:
    calls = _pending_call_summary(state)
    # Runtime-only: a live parked worker already reconciled its objective. A
    # newly started process must reconcile before exposing the persisted outbox.
    state["_live_parked_turn"] = (state.get("_current_turn_uid"), state.get("_turn_token"))
    checked_at = state.pop("_remote_tool_wait_checked_at", None)
    state["_restart_resume_recovery"] = {
        "status": "waiting_for_tool_results",
        "detail": detail,
        "turn_id": state.get("_current_turn_id"),
        "pending_calls": calls,
        "pending_call_count": len(calls),
        "preflight_checked_at": checked_at if isinstance(checked_at, (int, float)) else time.time(),
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    progress = turn_resources(state).on_progress
    if callable(progress):
        progress("Waiting for the IDE to reconnect and return pending tool results.")


def remote_tool_resume_suspended(state: dict[str, Any]) -> bool:
    recovery = state.get("_restart_resume_recovery")
    return (
        isinstance(recovery, dict)
        and recovery.get("status") == "waiting_for_tool_results"
        and recovery.get("turn_id") == state.get("_current_turn_id")
        and bool(state.get("_tool_calls_pending"))
        and bool(state.get("_turn_in_flight"))
    )


def suspended_remote_tool_wait_ready(state: dict[str, Any]) -> bool:
    if not remote_tool_resume_suspended(state):
        return False
    from tars.server.remote_tool_inbox_state import inbox_results

    pending = state["_tool_calls_pending"][-1]
    if not isinstance(pending, list) or not pending:
        return False
    expected = {
        str(call.get("call_id") or "")
        for call in pending if isinstance(call, dict) and call.get("call_id")
    }
    received = {
        str(result.get("tool_call_id") or "") for result in inbox_results(state)
    }
    from tars.agentic.tools.remote_tool_bridge import _execution_receipt_call_ids

    missing = expected - received
    calls = (
        ((state.get("_remote_tool_execution_by_turn") or {}).get(str(state["_current_turn_id"])) or {}).get("calls")
        or {}
    )
    recovery = state.get("_restart_resume_recovery") or {}
    checked_at = recovery.get("preflight_checked_at")
    min_failed_at = checked_at if isinstance(checked_at, (int, float)) else 0.0
    # Only a preflight failure observed after the last wait check warrants a new bounded wait.
    failed_observer = any(
        isinstance(observer.get("preflight_failed_at"), (int, float))
        and observer["preflight_failed_at"] > min_failed_at
        for cid in missing
        for observer in ((calls.get(cid) or {}).get("dispatch_observers") or {}).values()
    )
    return bool(expected) and (
        not missing or failed_observer or bool(_execution_receipt_call_ids(state, missing))
    )


def resume_suspended_remote_turn(
    ctx: Any, sid: str, state: dict[str, Any], *, signal_loop: Any = None,
) -> bool:
    from tars.server.session_recovery import _spawn_resume_worker
    from tars.server.session_store import session_save_lock

    with session_save_lock(sid):
        if state.get("_recovery_resume_active") or not suspended_remote_tool_wait_ready(state):
            return False
        recovery = state["_restart_resume_recovery"]
        recovery["status"] = "resuming"
        try:
            if _spawn_resume_worker(ctx, sid, state, signal_loop=signal_loop):
                return True
        except BaseException:
            recovery["status"] = "waiting_for_tool_results"
            raise
        recovery["status"] = "waiting_for_tool_results"
    return False
