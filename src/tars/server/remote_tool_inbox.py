"""Durable remote tool outbox/inbox keyed by (session, turn_id, call_id)."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from tars.runtime_context import turn_resources
from tars.server.remote_tool_dispatch_commit import record_outbox_dispatch as record_outbox_dispatch
from tars.server.remote_tool_inbox_state import (
    _inbox_bucket as _inbox_bucket,
)
from tars.server.remote_tool_inbox_state import (
    clear_pending_tool_calls as clear_pending_tool_calls,
)
from tars.server.remote_tool_inbox_state import (
    drain_inbox_results as drain_inbox_results,
)
from tars.server.remote_tool_inbox_state import (
    inbox_results as _inbox_results,
)
from tars.server.remote_tool_inbox_state import (
    pending_tool_call_ids as pending_tool_call_ids,
)
from tars.server.remote_tool_inbox_state import (
    register_pending_dispatch,
    rollback_pending_dispatch,
)
from tars.server.remote_tool_inbox_state import (
    remove_completed_pending_tool_calls as remove_completed_pending_tool_calls,
)
from tars.server.remote_tool_inbox_state import (
    rollback_inbox_results as _rollback_inbox_results,
)
from tars.server.remote_tool_inbox_state import (
    store_inbox_results as store_inbox_results,
)


class RemoteToolWaitCancelledError(Exception):
    """Raised when cancellation wakes a worker blocked on remote tool results."""


def remote_tool_dispatch_allowed(state: dict[str, Any]) -> bool:
    """Return whether this state may still send work to a remote client.

    Server-owned states install a session-liveness callback before their worker
    starts. Standalone states used by local callers and tests have no callback
    and retain their existing behavior.
    """
    if state.get("_session_deleted"):
        return False
    guard = state.get("_remote_tool_dispatch_allowed")
    if not callable(guard):
        return True
    return bool(guard())


def remote_tool_dispatch_deferred(state: dict[str, Any]) -> bool:
    """A restart worker owns the persisted batch while objective recovery runs."""
    return bool(
        state.get("_recovery_resume_active")
        and state.get("_objective_recovery_pending")
        and state.get("_tool_calls_pending")
        and not state.get("_session_deleted")
    )


def require_remote_tool_dispatch(state: dict[str, Any]) -> None:
    """Cancel dead-session work before creating, publishing, or consuming it."""
    if remote_tool_dispatch_allowed(state):
        return
    if remote_tool_dispatch_deferred(state):
        raise RemoteToolWaitCancelledError(
            "Remote tool dispatch is deferred until objective recovery completes."
        )
    cancel_result_broker(state)
    clear_pending_tool_calls(state)
    raise RemoteToolWaitCancelledError(
        "Remote tool dispatch cancelled because the session is no longer live."
    )


class RemoteToolResultBroker:
    """Thread-safe, call-ID-keyed delivery for concurrent remote tool waiters."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._results: dict[str, dict[str, Any]] = {}
        self._cancelled = False

    def cancel_waiters(self) -> None:
        """Wake every waiter and prevent this per-turn broker from being reused."""
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()

    @property
    def cancelled(self) -> bool:
        with self._condition:
            return self._cancelled

    def publish(self, results: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        accepted: list[dict[str, Any]] = []
        with self._condition:
            if self._cancelled:
                return accepted
            for item in results:
                if not isinstance(item, dict):
                    continue
                call_id = str(item.get("tool_call_id") or "")
                if not call_id or call_id in self._results:
                    continue
                self._results[call_id] = item
                accepted.append(item)
            if accepted:
                self._condition.notify_all()
        return accepted

    def wait_for(
        self,
        expected_call_ids: Iterable[str],
        *,
        timeout: float | None = None,
    ) -> list[dict[str, Any]] | None:
        expected = list(dict.fromkeys(str(call_id) for call_id in expected_call_ids if call_id))
        if not expected:
            return None
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._condition:
            while not all(call_id in self._results for call_id in expected):
                if self._cancelled:
                    raise RemoteToolWaitCancelledError()
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            if self._cancelled:
                raise RemoteToolWaitCancelledError()
            return [self._results.pop(call_id) for call_id in expected]

    def available_call_ids(self) -> set[str]:
        with self._condition:
            return set(self._results)

    # Queue-compatible methods keep older callers working while all keyed waits
    # migrate to wait_for(). They never back the main agent/subagent wait path.
    def put(self, payload: Any) -> None:
        if isinstance(payload, list):
            self.publish(payload)

    def get(self, timeout: float | None = None) -> list[dict[str, Any]]:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._condition:
            while not self._results:
                if self._cancelled:
                    raise RemoteToolWaitCancelledError()
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise queue.Empty
                self._condition.wait(remaining)
            if self._cancelled:
                raise RemoteToolWaitCancelledError()
            call_id = next(iter(self._results))
            return [self._results.pop(call_id)]


def reset_result_broker(
    state: dict[str, Any],
    *,
    restore_inbox: bool = False,
) -> RemoteToolResultBroker:
    """Install a fresh per-turn broker, optionally restoring durable results."""
    require_remote_tool_dispatch(state)
    broker = RemoteToolResultBroker()
    if restore_inbox:
        from tars.agentic.objective.objective_result_fence import promote_remote_results

        broker.publish(promote_remote_results(state, deepcopy(_inbox_results(state))))
    state["_tool_result_broker"] = broker
    state["_tool_result_queue"] = broker
    return broker


def clear_result_broker(state: dict[str, Any]) -> None:
    """Remove both the keyed broker and its historical compatibility alias."""
    state.pop("_tool_result_broker", None)
    state.pop("_tool_result_queue", None)


def cancel_result_broker(state: dict[str, Any]) -> None:
    """Wake blocked remote-tool workers before removing the per-turn broker."""
    broker = state.get("_tool_result_broker")
    if not isinstance(broker, RemoteToolResultBroker):
        broker = state.get("_tool_result_queue")
    if isinstance(broker, RemoteToolResultBroker):
        broker.cancel_waiters()
    clear_result_broker(state)


def restore_recovery_result_broker(state: dict[str, Any]) -> RemoteToolResultBroker:
    """Restore only the local receipt channel; dispatch stays recovery-fenced."""
    if state.get("_session_deleted"):
        raise RemoteToolWaitCancelledError("Recovery session was deleted.")
    broker = state.get("_tool_result_broker")
    if not isinstance(broker, RemoteToolResultBroker) or broker.cancelled:
        broker = RemoteToolResultBroker()
    state["_tool_result_broker"] = broker
    state["_tool_result_queue"] = broker
    return broker


def ensure_result_broker(state: dict[str, Any]) -> RemoteToolResultBroker:
    require_remote_tool_dispatch(state)
    existing = state.get("_tool_result_broker")
    if isinstance(existing, RemoteToolResultBroker):
        state["_tool_result_queue"] = existing
        return existing

    legacy_queue = state.get("_tool_result_queue")
    broker = reset_result_broker(state, restore_inbox=True)
    if isinstance(legacy_queue, queue.Queue):
        while True:
            try:
                payload = legacy_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(payload, list):
                broker.publish(payload)
    return broker


def _record_outbox_dispatch_uncommitted(
    state: dict[str, Any],
    batch_payload: list[dict[str, Any]],
    *,
    turn_id: int | None,
    deadline_s: float,
    original_name_by_call_id: dict[str, str] | None = None,
    original_args_by_call_id: dict[str, dict[str, Any]] | None = None,
) -> None:
    from tars.agentic.objective.objective_result_fence import capture_batch, receipt_owner, require_delegation
    from tars.agentic.pull_requests.pr_review_push import review_push_dispatch_changes
    from tars.agentic.pull_requests.pr_scope_persistence import apply_pr_scope_changes
    from tars.agentic.tools.remote_tool_recovery import bind_source_calls, source_tool_call

    require_delegation(state)
    bind_source_calls(state, batch_payload, original_name_by_call_id, original_args_by_call_id)
    state = receipt_owner(state)
    push_changes = {}
    for call in batch_payload:
        if call.get("name") == "CheckoutCommand":
            push_changes.update(review_push_dispatch_changes(state, call["call_id"], call["args"]))
    origins = state.get("_objective_result_origins") or {}
    capture_batch(state, [
        source_tool_call(call)
        for call in batch_payload if call["call_id"] not in origins
    ])
    origins = state.get("_objective_result_origins") or {}
    for call in batch_payload:
        if call["call_id"] in origins:
            call["objective_origin"] = deepcopy(origins[call["call_id"]])
    ensure_result_broker(state)  # Enforces liveness before any outbox side effects.
    dispatched_at = time.time()
    from tars.agentic.tools.serial_tool_batch import dispatch_tail
    from tars.server.remote_tool_identity import remote_tool_args_digest

    tail = dispatch_tail()
    state["_tool_outbox_turn_id"] = turn_id
    state["_tool_outbox_dispatched_at"] = dispatched_at
    state.pop("_tool_outbox_first_result_at", None)
    telemetry_by_turn = state.setdefault("_remote_tool_execution_by_turn", {})
    if isinstance(telemetry_by_turn, dict):
        turn_key = str(turn_id) if turn_id is not None else "unknown"
        turn_telemetry = telemetry_by_turn.setdefault(turn_key, {"calls": {}})
        if isinstance(turn_telemetry, dict):
            calls = turn_telemetry.setdefault("calls", {})
            if isinstance(calls, dict):
                for call in batch_payload:
                    if not isinstance(call, dict):
                        continue
                    call_id = str(call.get("call_id") or "")
                    if not call_id:
                        continue
                    calls[call_id] = {
                        "name": (original_name_by_call_id or {}).get(
                            call_id, str(call.get("name") or "")
                        ),
                        "args_digest": remote_tool_args_digest(
                            (original_args_by_call_id or {}).get(call_id, call.get("args") or {})
                        ),
                        "dispatched_at": dispatched_at,
                        "deadline_at": dispatched_at + deadline_s,
                        "deadline_seconds": deadline_s,
                        "last_progress_at": dispatched_at,
                        "completion_callback_at": None,
                        "execution_receipt_at": None,
                        "status": "awaiting_execution_receipt",
                        **(
                            {"undispatched_tail": tail, "source_iteration": call.get("source_iteration")}
                            if tail else {}
                        ),
                    }
            turn_telemetry["last_progress_at"] = dispatched_at
            turn_telemetry["timeout"] = None
    registration = register_pending_dispatch(state, batch_payload)
    journal = state.get("_session_journal")
    try:
        if callable(journal):
            event = {"kind": "remote_dispatch", "turn_id": turn_id, "batch": batch_payload}
            if push_changes:
                event["pr_scope_changes"] = push_changes
            recorded = journal(event)
            if push_changes and recorded is not True:
                raise RemoteToolWaitCancelledError("PR push dispatch was not durably recorded.")
        elif push_changes:
            apply_pr_scope_changes(state, push_changes)
    except BaseException:
        rollback_pending_dispatch(state, batch_payload, registration)
        raise


def filter_matching_tool_results(
    state: dict[str, Any],
    results: Any,
) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(results, list):
        return [], 0
    pending_ids = pending_tool_call_ids(state)
    filtered = [
        item
        for item in results
        if isinstance(item, dict) and str(item.get("tool_call_id") or "") in pending_ids
    ]
    return filtered, len(results) - len(filtered)


def _record_completion_callbacks(
    state: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    turn_id: int | None,
    digests: dict[str, str],
) -> None:
    telemetry_by_turn = state.get("_remote_tool_execution_by_turn")
    if not isinstance(telemetry_by_turn, dict):
        return
    turn_telemetry = telemetry_by_turn.get(str(turn_id) if turn_id is not None else "unknown")
    if not isinstance(turn_telemetry, dict):
        return
    calls = turn_telemetry.get("calls")
    if not isinstance(calls, dict):
        return
    received_at = time.time()
    for result in results:
        call_id = str(result.get("tool_call_id") or "")
        call = calls.get(call_id)
        if not isinstance(call, dict):
            continue
        call["completion_callback_at"] = received_at
        call["committed_result_digest"] = digests[call_id]
        call["last_progress_at"] = received_at
        call["status"] = "completion_callback_received"
        from tars.server.execution_timing import execution_timing

        timing = execution_timing(result.get("execution_timing"))
        if timing is not None:
            call["executor_timing"] = timing
            call["executor_clock_domain"] = timing.get("executor_clock_domain")
    turn_telemetry["last_progress_at"] = received_at


def record_remote_tool_wait_progress(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    missing_call_ids: Iterable[str],
    waited_s: float,
) -> None:
    """Record that the server is still waiting for the listed remote callbacks."""
    telemetry_by_turn = state.get("_remote_tool_execution_by_turn")
    if not isinstance(telemetry_by_turn, dict):
        return
    turn_telemetry = telemetry_by_turn.get(str(turn_id) if turn_id is not None else "unknown")
    if not isinstance(turn_telemetry, dict):
        return
    observed_at = time.time()
    calls = turn_telemetry.get("calls")
    if isinstance(calls, dict):
        for raw_call_id in missing_call_ids:
            call = calls.get(str(raw_call_id or ""))
            if isinstance(call, dict) and call.get("completion_callback_at") is None:
                call["last_progress_at"] = observed_at
                call["last_progress_kind"] = "server_waiting_for_completion_callback"
                call["waited_seconds"] = waited_s
    turn_telemetry["last_progress_at"] = observed_at
    turn_telemetry["last_progress_kind"] = "server_waiting_for_completion_callback"


def record_remote_tool_timeout(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    expected_call_ids: Iterable[str],
    deadline_s: float,
    batch_call_ids: Iterable[str] | None = None,
    timeout_source: str = "server_remote_tool_results_deadline",
    timeout_classification: str = "no_completion_callback",
) -> None:
    telemetry_by_turn = state.get("_remote_tool_execution_by_turn")
    if not isinstance(telemetry_by_turn, dict):
        return
    turn_telemetry = telemetry_by_turn.get(str(turn_id) if turn_id is not None else "unknown")
    if not isinstance(turn_telemetry, dict):
        return
    calls = turn_telemetry.get("calls")
    if not isinstance(calls, dict):
        return
    timed_out_at = time.time()
    missing: list[str] = []
    completed: list[str] = []
    batch_call_ids = list(
        dict.fromkeys(
            str(call_id or "") for call_id in (batch_call_ids or expected_call_ids) if call_id
        )
    )
    for raw_call_id in expected_call_ids:
        call_id = str(raw_call_id or "")
        call = calls.get(call_id)
        if not isinstance(call, dict):
            continue
        if call.get("completion_callback_at") is None:
            call["status"] = (
                "execution_unknown" if timeout_classification == "no_execution_receipt"
                else "preflight_failed" if timeout_classification == "preflight_failed"
                else "timed_out"
            )
            call["timeout_source"] = timeout_source
            call["timeout_classification"] = timeout_classification
            call["timed_out_at"] = timed_out_at
            missing.append(call_id)
        else:
            completed.append(call_id)
    receipt_call_ids = [
        call_id
        for call_id in batch_call_ids
        if isinstance(calls.get(call_id), dict)
        and isinstance(calls[call_id].get("execution_receipt_at"), (int, float))
    ]
    dispatch_times = [
        calls[call_id].get("dispatched_at")
        for call_id in batch_call_ids
        if isinstance(calls.get(call_id), dict)
        and isinstance(calls[call_id].get("dispatched_at"), (int, float))
    ]
    dispatched_at = min(dispatch_times) if dispatch_times else None
    turn_telemetry["timeout"] = {
        "occurred_at": timed_out_at,
        "deadline_seconds": deadline_s,
        "source": timeout_source,
        "classification": (
            (
                "partial_completion_callbacks"
                if completed and missing
                else "no_completion_callbacks"
            )
            if timeout_classification == "no_completion_callback"
            else timeout_classification
        ),
        "missing_call_ids": missing,
        "completed_call_ids": completed,
        "batch_call_ids": batch_call_ids,
        "execution_receipt_call_ids": receipt_call_ids,
        "unacknowledged_call_ids": [
            call_id for call_id in batch_call_ids if call_id not in receipt_call_ids
        ],
        "dispatch_started_at": dispatched_at,
        "elapsed_since_dispatch_seconds": (
            timed_out_at - dispatched_at if dispatched_at is not None else None
        ),
    }


def accept_tool_results(
    state: dict[str, Any],
    results: Any,
    *,
    turn_id: int | None,
) -> tuple[list[dict[str, Any]], str | None]:
    filtered, stale_count = filter_matching_tool_results(state, results)
    if not filtered:
        if stale_count > 0:
            return [], "no matching pending tool calls"
        return [], "empty"
    deferred = remote_tool_dispatch_deferred(state)
    broker = state.get("_tool_result_broker") if deferred else ensure_result_broker(state)
    if not isinstance(broker, RemoteToolResultBroker):
        return [], "recovery broker unavailable"
    from tars.agentic.evidence.invocation_output import credential_redacted_output

    # The durable inbox/journal must never persist raw Shell credentials.
    origins = state.get("_objective_result_origins") or {}
    pending = {call["call_id"]: call for batch in state.get("_tool_calls_pending") or []
               for call in batch}
    filtered = deepcopy(filtered)
    from tars.agentic.tools.tool_image_input import image_receipt
    from tars.server.remote_result_observations import result_digest

    image_data: dict[str, str] = {}
    digests = {}
    for result in filtered:
        call_id = result.get("tool_call_id")
        if call_id not in digests:
            digests[call_id] = result_digest(result)
        name = (origins.get(call_id) or {}).get("name") or (pending.get(call_id) or {}).get("name")
        data_url = result.pop("image_data_url", None)
        if name == "ViewImage":
            if isinstance(data_url, str):
                try:
                    result["content"] = image_receipt(
                        data_url, str((pending.get(call_id) or {}).get("args", {}).get("path") or "workspace image")
                    )
                    image_data[str(call_id)] = data_url
                except ValueError as exc:
                    result["content"] = f"ERROR: ViewImage rejected image: {exc}"
            elif not str(result.get("content") or "").startswith("ERROR:"):
                result["content"] = "ERROR: ViewImage did not return an image."
        elif data_url is not None:
            result["content"] = "ERROR: unexpected image data from a non-image tool."
        if name == "Shell":
            result["content"] = credential_redacted_output(str(result.get("content") or ""))
    accepted = store_inbox_results(state, filtered, turn_id=turn_id)
    if not accepted:
        return [], "duplicate tool results"
    viewed = state.setdefault("_turn_viewed_images", {})
    for result in accepted:
        call_id = str(result.get("tool_call_id") or "")
        if call_id in image_data:
            viewed[call_id] = image_data[call_id]
    from tars.server.remote_result_observations import commit_result_observations

    try:
        messages = commit_result_observations(
            state, accepted, turn_id=turn_id,
            names={call_id: (origins.get(call_id) or {}).get("name") or call.get("name")
                   for call_id, call in pending.items()},
            record_callbacks=lambda state, results, turn_id: _record_completion_callbacks(
                state, results, turn_id=turn_id, digests=digests),
        )
    except BaseException:
        _rollback_inbox_results(state, accepted)
        for result in accepted:
            viewed.pop(str(result.get("tool_call_id") or ""), None)
        raise
    from tars.agentic.objective.objective_result_fence import promote_remote_results

    # Transport receipts remain historical; only fenced content reaches the waiter.
    promoted = accepted if deferred else promote_remote_results(state, deepcopy(accepted))
    if not deferred:
        broker.publish(promoted)
    progress = turn_resources(state).on_progress
    if callable(progress):
        for message in messages:
            progress(message)
    return promoted, None


def publish_recovered_inbox_results(state: dict[str, Any]) -> None:
    """Release persisted early results after objective reconciliation."""
    from tars.agentic.objective.objective_result_fence import promote_remote_results

    broker = ensure_result_broker(state)
    results = _inbox_results(state)
    if results:
        broker.publish(promote_remote_results(state, deepcopy(results)))
