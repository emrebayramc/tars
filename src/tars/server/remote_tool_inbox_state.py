"""Briefly locked access to the durable remote-tool inbox and pending batches."""
from __future__ import annotations

import threading
from copy import deepcopy
from typing import Any

_locks_guard = threading.Lock()
_locks: dict[str, Any] = {}
REMOTE_TOOL_STATE_KEYS = frozenset({"_tool_calls_pending", "_tool_result_inbox"})


def _owner_lock(state: dict[str, Any]):
    sid = state.get("_remote_inbox_session_id") or state.get("session_id") or state.get("id")
    with _locks_guard:
        return _locks.setdefault(str(sid or ""), threading.RLock())


def pending_tool_call_ids(state: dict[str, Any]) -> set[str]:
    with _owner_lock(state):
        pending = state.get("_tool_calls_pending")
        if not isinstance(pending, list):
            return set()
        return {
            str(item["call_id"])
            for batch in pending if isinstance(batch, list)
            for item in batch if isinstance(item, dict) and item.get("call_id")
        }


def snapshot_remote_tool_state(state: dict[str, Any]) -> dict[str, Any]:
    with _owner_lock(state):
        return {key: deepcopy(state[key]) for key in REMOTE_TOOL_STATE_KEYS if key in state}


def clear_pending_tool_calls(state: dict[str, Any], *, discard: bool = False) -> None:
    with _owner_lock(state):
        pending = state.get("_tool_calls_pending")
        if isinstance(pending, list):
            pending.clear()
        if discard:
            state.pop("_tool_calls_pending", None)


def abandon_remote_tool_wait(state, missing_call_ids, *, expected_turn):
    """Discard the interrupted batch without granting another execution lease."""
    from tars.server.session_store import session_persistence_authority

    with session_persistence_authority(state) as allowed:
        if not allowed or _turn_identity(state) != expected_turn:
            return False
        retire_unleased_review_pushes(state, missing_call_ids, expected_turn=expected_turn)
        clear_pending_tool_calls(state, discard=True)
        return True


def _turn_identity(state):
    return state.get("_current_turn_uid"), state.get("_turn_token")


def retire_unleased_review_pushes(state, missing_call_ids, *, expected_turn):
    """Clear only the exact abandoned push when no executor had permission to run it."""
    from tars.agentic.objective.objective_result_fence import argument_digest
    from tars.agentic.pull_requests.pr_review_push import record_unapplied_review_push
    from tars.server.session_store import session_persistence_authority

    with session_persistence_authority(state) as allowed:
        pushes = state.get("_pending_pr_review_pushes")
        if not allowed or _turn_identity(state) != expected_turn or not pushes:
            return
        missing = set(missing_call_ids)
        calls = {
            call["call_id"]: call for batch in state.get("_tool_calls_pending") or []
            for call in batch if call.get("name") == "CheckoutCommand" and call["call_id"] in missing
        }
        received = {result["tool_call_id"] for result in inbox_results(state)}
        turn = (state.get("_remote_tool_execution_by_turn") or {}).get(str(state.get("_current_turn_id"))) or {}
        leases = state.get("_remote_tool_leases") or {}
        for reference, push in pushes.items():
            call_id = push["checkout_call_id"]
            call = calls.get(call_id)
            dispatch = (turn.get("calls") or {}).get(call_id)
            if (call is None or not dispatch or push.get("acknowledged")
                    or push["turn_uid"] != expected_turn[0]
                    or call_id in received or call_id in leases
                    or dispatch.get("execution_receipt_at") is not None
                    or dispatch.get("completion_callback_at") is not None
                    or argument_digest(call["args"]) != push["checkout_arguments_digest"]):
                continue
            pending = state["_tool_calls_pending"]
            previous_batches = list(pending)
            previous_status = dispatch["status"]
            # The journal must see the call removed so recovery cannot offer a lease for it.
            remove_completed_pending_tool_calls(state, [{"tool_call_id": call_id}], checkpointed=True)
            dispatch["status"] = "not_executed"
            try:
                record_unapplied_review_push(state, reference, push)
            except BaseException:
                pending[:] = previous_batches
                dispatch["status"] = previous_status
                raise


def close_missing_review_snapshots(state, call_ids: set[str]) -> None:
    """Stop accepting receipts for timed-out snapshots while the caller holds the save lock."""
    with _owner_lock(state):
        missing = _review_snapshot_ids(state, call_ids) - {
            result["tool_call_id"] for result in inbox_results(state)
        }
        remove_completed_pending_tool_calls(
            state, [{"tool_call_id": call_id} for call_id in missing], checkpointed=True,
        )


def _review_snapshot_ids(state: dict[str, Any], call_ids: set[str]) -> set[str]:
    if not call_ids or not state.get("_pending_pr_review_pushes"):
        return set()
    from tars.agentic.pull_requests.pr_review_push import review_push_snapshot_reference

    return {
        call["call_id"] for batch in state.get("_tool_calls_pending") or []
        for call in batch if call.get("call_id") in call_ids
        and call.get("name") == "GetPullRequestSnapshot"
        and review_push_snapshot_reference(state, call.get("args") or {}) is not None
    }


def remove_completed_pending_tool_calls(
    state: dict[str, Any], results: Any, *, checkpointed: bool = False,
) -> None:
    if not isinstance(results, list):
        return
    completed_ids = {
        str(item.get("tool_call_id") or "")
        for item in results if isinstance(item, dict) and item.get("tool_call_id")
    }
    if not completed_ids:
        return
    with _owner_lock(state):
        if not checkpointed:
            completed_ids -= _review_snapshot_ids(state, completed_ids)
        pending = state.get("_tool_calls_pending")
        if not isinstance(pending, list):
            return
        remaining_batches = []
        for batch in pending:
            if not isinstance(batch, list):
                continue
            remaining = [
                item for item in batch
                if not isinstance(item, dict) or str(item.get("call_id") or "") not in completed_ids
            ]
            if remaining:
                remaining_batches.append(batch if len(remaining) == len(batch) else remaining)
        pending[:] = remaining_batches


def register_pending_dispatch(state: dict[str, Any], batch: list[dict[str, Any]]):
    with _owner_lock(state):
        pending = state.get("_tool_calls_pending")
        created = not isinstance(pending, list)
        if created:
            pending = []
            state["_tool_calls_pending"] = pending
        added = batch not in pending
        if added:
            pending.append(batch)
        return added, created


def rollback_pending_dispatch(
    state: dict[str, Any], batch: list[dict[str, Any]], registration,
) -> None:
    added, created = registration
    if not added:
        return
    with _owner_lock(state):
        pending = state.get("_tool_calls_pending")
        if isinstance(pending, list):
            pending[:] = [item for item in pending if item is not batch]
            if not pending and created:
                state.pop("_tool_calls_pending", None)


def _inbox_bucket(state: dict[str, Any]) -> dict[str, Any]:
    with _owner_lock(state):
        inbox = state.get("_tool_result_inbox")
        if not isinstance(inbox, dict):
            inbox = {}
            state["_tool_result_inbox"] = inbox
        return inbox


def inbox_results(state: dict[str, Any]) -> list[dict[str, Any]]:
    with _owner_lock(state):
        by_call_id = _inbox_bucket(state).get("by_call_id")
        if not isinstance(by_call_id, dict):
            return []
        pending = pending_tool_call_ids(state)
        return [item for call_id, item in by_call_id.items()
                if call_id in pending and isinstance(item, dict)]


def store_inbox_results(
    state: dict[str, Any], results: list[dict[str, Any]], *, turn_id: int | None,
) -> list[dict[str, Any]]:
    with _owner_lock(state):
        inbox = _inbox_bucket(state)
        by_call_id = inbox.get("by_call_id")
        if not isinstance(by_call_id, dict):
            by_call_id = {}
            inbox["by_call_id"] = by_call_id
        if turn_id is not None:
            inbox["turn_id"] = turn_id
        accepted = []
        for item in results:
            if not isinstance(item, dict):
                continue
            call_id = str(item.get("tool_call_id") or "")
            if not call_id or call_id in by_call_id:
                continue
            by_call_id[call_id] = item
            accepted.append(item)
        return accepted


def rollback_inbox_results(state: dict[str, Any], results: list[dict[str, Any]]) -> None:
    with _owner_lock(state):
        inbox = state.get("_tool_result_inbox")
        if not isinstance(inbox, dict):
            return
        by_call_id = inbox.get("by_call_id")
        if not isinstance(by_call_id, dict):
            return
        for item in results:
            by_call_id.pop(str(item.get("tool_call_id") or ""), None)
        if not by_call_id:
            inbox.pop("by_call_id", None)


def drain_inbox_results(
    state: dict[str, Any], expected_call_ids: list[str],
) -> list[dict[str, Any]] | None:
    if not expected_call_ids:
        return None
    with _owner_lock(state):
        retained = _review_snapshot_ids(state, set(expected_call_ids))
    expected_call_ids = [call_id for call_id in expected_call_ids if call_id not in retained]
    if not expected_call_ids:
        return None
    expected = set(expected_call_ids)
    pending_pushes = state.get("_pending_pr_review_pushes") or {}
    push_calls = {
        push.get("checkout_call_id") for push in pending_pushes.values()
        if not push.get("acknowledged")
    } & expected
    if not push_calls:
        return _drain_inbox_results(state, expected_call_ids)

    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.pull_requests.pr_review_push import reconcile_review_push_checkout
    from tars.server.session_store import session_persistence_authority

    # Publish the historical outcome while the exact command and raw receipt
    # are still recoverable, and before a snapshot can cover their retirement.
    with session_persistence_authority(state) as allowed:
        if not allowed:
            from tars.server.remote_tool_inbox import RemoteToolWaitCancelledError

            raise RemoteToolWaitCancelledError("Session is no longer active.")
        results = {
            result["tool_call_id"]: result for result in inbox_results(state)
            if result["tool_call_id"] in push_calls
        }
        if results.keys() != push_calls:
            raise ObjectiveRuntimeError("pending_checkpoint", "Durable checkout receipt is unavailable.")
        for batch in state.get("_tool_calls_pending") or []:
            for call in batch:
                call_id = call.get("call_id")
                result = results.get(call_id)
                if (
                    call.get("name") == "CheckoutCommand"
                    and result
                    and result.get("execution_status") == "not_executed"
                ):
                    from tars.agentic.objective.objective_result_fence import argument_digest
                    from tars.agentic.pull_requests.pr_review_push import record_unapplied_review_push

                    dispatch = (state.get("_remote_tool_execution_by_turn") or {}).get(
                        str(state.get("_current_turn_id")), {}).get("calls", {}).get(call_id, {})
                    for reference, push in list(pending_pushes.items()):
                        if (dispatch.get("status") == "not_executed" and dispatch.get("execution_receipt_at") is None
                                and push.get("checkout_call_id") == call_id and not push.get("acknowledged")
                                and push.get("turn_uid") == state.get("_current_turn_uid")
                                and push.get("checkout_arguments_digest") == argument_digest(call.get("args") or {})):
                            record_unapplied_review_push(state, reference, push)
                if (call.get("name") == "CheckoutCommand" and result is not None
                        and result.get("execution_status") not in {"not_executed", "unknown"}):
                    reconcile_review_push_checkout(
                        state, call_id, call.get("args") or {}, result.get("content"),
                    )
        return _drain_inbox_results(state, expected_call_ids)


def _drain_inbox_results(
    state: dict[str, Any], expected_call_ids: list[str],
) -> list[dict[str, Any]] | None:
    with _owner_lock(state):
        inbox = state.get("_tool_result_inbox")
        if not isinstance(inbox, dict):
            return None
        by_call_id = inbox.get("by_call_id")
        if not isinstance(by_call_id, dict):
            return None
        received = {
            call_id: by_call_id[call_id]
            for call_id in expected_call_ids
            if isinstance(by_call_id.get(call_id), dict)
        }
        if set(received) != set(expected_call_ids):
            return None
        ordered = [received[call_id] for call_id in expected_call_ids]
        for call_id in expected_call_ids:
            by_call_id.pop(call_id, None)
        if not by_call_id:
            inbox.pop("by_call_id", None)
        remove_completed_pending_tool_calls(state, ordered, checkpointed=True)
        return ordered


def retire_review_snapshots(state: dict[str, Any], call_ids: set[str]) -> None:
    """Only retire a review snapshot after its evidence publisher checkpoints it."""
    with _owner_lock(state):
        review_ids = _review_snapshot_ids(state, call_ids)
        ready_ids = [result["tool_call_id"] for result in inbox_results(state)
                     if result["tool_call_id"] in review_ids]
        if ready_ids:
            _drain_inbox_results(state, ready_ids)
