"""Helpers for coordinating remote tool results within a single agent turn."""

from __future__ import annotations

import json
import queue
import time
from collections.abc import Iterable
from typing import Any

from tars.agentic.tools.tool_timeout import (
    remote_tool_receipt_deadline_s,
    remote_tool_results_deadline_s,
)
from tars.runtime_context import turn_resources
from tars.server.remote_tool_inbox import (
    RemoteToolResultBroker,
    drain_inbox_results,
    ensure_result_broker,
    record_remote_tool_wait_progress,
    remote_tool_dispatch_allowed,
    remove_completed_pending_tool_calls,
    require_remote_tool_dispatch,
)

__all__ = [
    "RemoteToolResultsDeadlineExceededError",
    "TurnSupersededError",
    "TurnSuperseded",
    "_turn_was_invalidated",
    "_remote_tool_results_deadline_s",
    "_wait_remote_tool_results",
    "remote_tool_timeout_results",
    "remote_tool_timeout_interruption_message",
]


class RemoteToolResultsDeadlineExceededError(RuntimeError):
    """The remote executor did not return its expected results before the deadline."""

    def __init__(
        self,
        message: str,
        *,
        deadline_s: float | None = None,
        missing_call_ids: Iterable[str] = (),
        partial_results: Iterable[dict[str, Any]] = (),
        timeout_source: str = "server_remote_tool_results_deadline",
        classification: str = "no_completion_callback",
    ) -> None:
        super().__init__(message)
        self.deadline_s = deadline_s
        self.timeout_source = timeout_source
        self.classification = classification
        self.missing_call_ids = tuple(str(call_id) for call_id in missing_call_ids if call_id)
        self.partial_results = tuple(
            dict(result) for result in partial_results if isinstance(result, dict)
        )


def remote_tool_timeout_results(
    state: dict[str, Any],
    batch: list[tuple[str, str, dict[str, Any]]],
    error: RemoteToolResultsDeadlineExceededError,
) -> list[dict[str, Any]]:
    """Turn a remote deadline into per-call model-visible tool outputs."""
    partial_by_id = {
        str(result.get("tool_call_id") or ""): result
        for result in error.partial_results
        if result.get("tool_call_id")
    }
    missing = set(error.missing_call_ids)
    deadline_s = error.deadline_s
    results: list[dict[str, Any]] = []
    for call_id, name, _args in batch:
        partial = partial_by_id.get(call_id)
        if partial is not None:
            results.append(partial)
            continue
        if call_id not in missing:
            continue
        results.append(
            {
                "tool_call_id": call_id,
                "is_error": True,
                "execution_status": "unknown",
                "content": json.dumps(
                    {
                        "status": "timeout",
                        "error_type": "remote_tool_results_deadline_exceeded",
                        "tool_call_id": call_id,
                        "tool_name": name,
                        "deadline_seconds": deadline_s,
                        "timeout_source": error.timeout_source,
                        "classification": error.classification,
                        "message": (
                            "No client claimed an execution lease before the deadline."
                            if error.classification == "no_execution_receipt"
                            else (
                                "The client could not complete preflight before claiming an "
                                "execution lease."
                            )
                            if error.classification == "preflight_failed"
                            else (
                                "The remote executor did not return a completion callback before "
                                "the deadline."
                            )
                        ),
                    },
                    sort_keys=True,
                ),
            }
        )
    return results


class TurnSupersededError(Exception):
    """HTTP layer rotated _turn_token while this coroutine waited on remote IDE tools."""


TurnSuperseded = TurnSupersededError


def _turn_was_invalidated(state: dict[str, Any], turn_ref: object) -> bool:
    return not remote_tool_dispatch_allowed(state) or (
        turn_ref is not None and state.get("_turn_token") != turn_ref
    )


def _remote_tool_results_deadline_s(
    batch: list[tuple[str, str, dict[str, Any]]] | None = None,
    *,
    state: dict[str, Any] | None = None,
) -> float:
    _ = state
    return remote_tool_results_deadline_s(batch)


def _pending_tool_call_lookup(
    state: dict[str, Any],
) -> dict[str, tuple[str, dict[str, Any]]]:
    pending = state.get("_tool_calls_pending")
    if not isinstance(pending, list):
        return {}
    lookup: dict[str, tuple[str, dict[str, Any]]] = {}
    for batch in pending:
        if not isinstance(batch, list):
            continue
        for item in batch:
            if not isinstance(item, dict):
                continue
            call_id = str(item.get("call_id") or "")
            if not call_id:
                continue
            name = str(item.get("name") or "")
            args = item.get("args")
            lookup[call_id] = (name, args if isinstance(args, dict) else {})
    return lookup


_REDACTED_ARG_KEY_HINTS = (
    "key",
    "token",
    "secret",
    "password",
    "authorization",
    "cookie",
)


def _format_tool_args_preview(args: dict[str, Any]) -> str:
    if not args:
        return ""
    entries = list(args.items())
    parts: list[str] = []
    for raw_key, value in entries[:4]:
        key = str(raw_key)
        key_lower = key.lower()
        if any(hint in key_lower for hint in _REDACTED_ARG_KEY_HINTS):
            value_preview = "<redacted>"
        else:
            value_preview = repr(value)
            if len(value_preview) > 60:
                value_preview = f"{value_preview[:57]}..."
        parts.append(f"{key}={value_preview}")
    if len(entries) > 4:
        parts.append(f"+{len(entries) - 4} more")
    return ", ".join(parts)


def _format_missing_tool_call_preview(
    state: dict[str, Any],
    *,
    missing: list[str],
) -> str:
    lookup = _pending_tool_call_lookup(state)
    formatted: list[str] = []
    for call_id in missing[:3]:
        name, args = lookup.get(call_id, ("", {}))
        if not name:
            formatted.append(call_id)
            continue
        args_preview = _format_tool_args_preview(args)
        if args_preview:
            formatted.append(f"{name}({args_preview}) [{call_id}]")
        else:
            formatted.append(f"{name} [{call_id}]")
    if len(missing) > 3:
        formatted.append(f"+{len(missing) - 3} more")
    return ", ".join(formatted)


def _emit_tool_wait_progress(
    state: dict[str, Any],
    *,
    missing: list[str],
    completed: int,
    total: int,
    waited_s: float,
) -> None:
    from tars.server.stream_state import _emit_progress_line

    preview = _format_missing_tool_call_preview(state, missing=missing)
    prefix = f"{max(0, int(waited_s))}s elapsed; "
    if completed:
        prefix += f"{completed}/{total} remote tool results received; "
    if preview:
        _emit_progress_line(
            state,
            f"{prefix}waiting on remote tool result(s): {preview}",
        )
    else:
        _emit_progress_line(state, f"{prefix}waiting on remote tool result(s).")
    signal = turn_resources(state).signal_sse
    if callable(signal):
        signal()


def remote_tool_timeout_interruption_message(state: dict[str, Any]) -> str:
    """Describe the latest remote-tool deadline with safe per-call metadata."""
    telemetry_by_turn = state.get("_remote_tool_execution_by_turn")
    turn_id = state.get("_current_turn_id")
    telemetry = (
        telemetry_by_turn.get(str(turn_id))
        if isinstance(telemetry_by_turn, dict) and isinstance(turn_id, int)
        else None
    )
    timeout = telemetry.get("timeout") if isinstance(telemetry, dict) else None
    calls = telemetry.get("calls") if isinstance(telemetry, dict) else None
    fallback = (
        "The remote tool executor did not return its result before the deadline, "
        "so this turn was interrupted safely."
    )
    if not isinstance(timeout, dict) or not isinstance(calls, dict):
        return fallback
    missing = timeout.get("missing_call_ids")
    if not isinstance(missing, list) or not missing:
        return fallback
    labels = [
        f"{str(calls.get(call_id, {}).get('name') or 'tool')} [{call_id}]"
        for call_id in missing[:3]
        if isinstance(call_id, str)
    ]
    suffix = f" +{len(missing) - len(labels)} more" if len(missing) > len(labels) else ""
    deadline_s = timeout.get("deadline_seconds")
    source = timeout.get("source")
    deadline = f" after {deadline_s:.0f}s" if isinstance(deadline_s, (int, float)) else ""
    source_detail = f" Timeout source: {source}." if isinstance(source, str) and source else ""
    classification = timeout.get("classification")
    if classification == "preflight_failed":
        return (
            f"Remote tool execution could not start: preflight failed for "
            f"{', '.join(labels)}{suffix}." + source_detail
        )
    wait_kind = (
        "no execution lease for"
        if classification == "no_execution_receipt"
        else "no completion callback for"
    )
    return (
        f"Remote tool execution timed out{deadline}: {wait_kind} "
        f"{', '.join(labels)}{suffix}." + source_detail
    )


def _execution_receipt_call_ids(
    state: dict[str, Any], expected_call_ids: set[str]
) -> set[str]:
    from tars.agentic.objective.objective_result_fence import receipt_owner

    owner = receipt_owner(state)
    telemetry_by_turn = owner.get("_remote_tool_execution_by_turn")
    turn_id = owner.get("_current_turn_id")
    turn_telemetry = (
        telemetry_by_turn.get(str(turn_id))
        if isinstance(telemetry_by_turn, dict) and isinstance(turn_id, int)
        else None
    )
    calls = turn_telemetry.get("calls") if isinstance(turn_telemetry, dict) else None
    receipts = (
        {
            call_id
            for call_id in expected_call_ids
            if isinstance(calls.get(call_id), dict)
            and isinstance(calls[call_id].get("execution_receipt_at"), (int, float))
        }
        if isinstance(calls, dict)
        else set()
    )
    leases = owner.get("_remote_tool_leases")
    if isinstance(leases, dict):
        receipts.update(
            call_id
            for call_id in expected_call_ids
            if isinstance(leases.get(call_id), dict)
            and isinstance(leases[call_id].get("execution_receipt_at"), (int, float))
        )
    return receipts


def _dispatch_receipt_call_ids(
    state: dict[str, Any], expected_call_ids: set[str]
) -> set[str]:
    from tars.agentic.objective.objective_result_fence import receipt_owner

    owner = receipt_owner(state)
    telemetry_by_turn = owner.get("_remote_tool_execution_by_turn")
    turn_id = owner.get("_current_turn_id")
    turn_telemetry = (
        telemetry_by_turn.get(str(turn_id))
        if isinstance(telemetry_by_turn, dict) and isinstance(turn_id, int)
        else None
    )
    calls = turn_telemetry.get("calls") if isinstance(turn_telemetry, dict) else None
    if not isinstance(calls, dict):
        return set()
    return {
        call_id for call_id in expected_call_ids
        if isinstance(calls.get(call_id), dict)
        and isinstance(calls[call_id].get("dispatch_received_at"), (int, float))
    }


def _preflight_failed_call_ids(
    state: dict[str, Any], expected_call_ids: set[str]
) -> set[str]:
    from tars.agentic.objective.objective_result_fence import receipt_owner

    owner = receipt_owner(state)
    telemetry_by_turn = owner.get("_remote_tool_execution_by_turn")
    turn_id = owner.get("_current_turn_id")
    turn_telemetry = (
        telemetry_by_turn.get(str(turn_id))
        if isinstance(telemetry_by_turn, dict) and isinstance(turn_id, int)
        else None
    )
    calls = turn_telemetry.get("calls") if isinstance(turn_telemetry, dict) else None
    if not isinstance(calls, dict):
        return set()
    failed: set[str] = set()
    for call_id in expected_call_ids:
        call = calls.get(call_id)
        observers = call.get("dispatch_observers") if isinstance(call, dict) else None
        if (isinstance(observers, dict) and observers
                and all(isinstance(observer, dict)
                        and isinstance(observer.get("preflight_failed_at"), (int, float))
                        for observer in observers.values())):
            failed.add(call_id)
    return failed


def _take_ready_remote_results(broker, state, expected_order):
    if not expected_order:
        return None
    results = broker.wait_for(expected_order, timeout=0)
    if results is None:
        return None
    require_remote_tool_dispatch(state)
    from tars.agentic.objective.objective_result_fence import promote_remote_results

    promote_remote_results(state, results)
    drain_inbox_results(state, expected_order)
    remove_completed_pending_tool_calls(state, results)
    return results


def _wait_remote_tool_results(
    tool_result_queue: Any,
    state: dict[str, Any],
    turn_ref: object | None,
    deadline_s: float | None = None,
    expected_call_ids: Iterable[str] | None = None,
    receipt_deadline_s: float | None = None,
) -> list[dict[str, Any]]:
    require_remote_tool_dispatch(state)
    if deadline_s is None:
        deadline_s = _remote_tool_results_deadline_s(state=state)
    if receipt_deadline_s is None:
        receipt_deadline_s = remote_tool_receipt_deadline_s(results_deadline_s=deadline_s)
    expected_order: list[str] = []
    seen_expected: set[str] = set()
    for raw_call_id in expected_call_ids or []:
        call_id = str(raw_call_id or "")
        if call_id and call_id not in seen_expected:
            seen_expected.add(call_id)
            expected_order.append(call_id)

    broker = (
        tool_result_queue
        if isinstance(tool_result_queue, RemoteToolResultBroker)
        else ensure_result_broker(state)
    )
    expected_set = set(expected_order)
    wait_ref = state.get("_turn_token") if turn_ref is None else turn_ref
    from tars.agentic.tools.remote_unclaimed import settle_unclaimed

    settle_unclaimed(state, broker, expected_set & (state.get("_tool_calls_restored_from_disk") or set()),
                     wait_ref, restored=True)
    pending_calls = _pending_tool_call_lookup(state)
    read_only = bool(expected_set) and all(
        pending_calls.get(call_id, ("", {}))[0] in {"Read", "FileOutline", "Grep", "Glob"}
        for call_id in expected_set
    )
    receipt_grace_deadline = (
        max(receipt_deadline_s, min(deadline_s - 0.5, receipt_deadline_s + 45.0))
        if read_only else receipt_deadline_s
    )
    preflight_deadline = min(deadline_s - 0.5, receipt_grace_deadline + 45.0)
    receipt_reminder_sent = False
    started = time.monotonic()
    deadline = started + deadline_s
    last_progress_at = 0.0

    while True:
        require_remote_tool_dispatch(state)
        if turn_ref is not None and _turn_was_invalidated(state, turn_ref):
            raise TurnSupersededError()

        remote_results = _take_ready_remote_results(broker, state, expected_order)
        if remote_results is not None:
            return remote_results

        responder = turn_resources(state).on_remote_wait
        if callable(responder) and time.monotonic() < deadline:
            responder(state, expected_order, wait_ref)
            require_remote_tool_dispatch(state)
            if turn_ref is not None and _turn_was_invalidated(state, turn_ref):
                raise TurnSupersededError()
            # Replies are synchronous; callbacks may have arrived while answering.
            remote_results = _take_ready_remote_results(broker, state, expected_order)
            if remote_results is not None:
                return remote_results

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            from tars.agentic.tools.remote_tool_deadline import resolve_remote_tool_deadline

            return resolve_remote_tool_deadline(
                state, broker, expected_order, wait_ref, deadline_s=deadline_s,
            )

        elapsed = time.monotonic() - started
        if read_only and not receipt_reminder_sent and elapsed >= receipt_deadline_s:
            signal = turn_resources(state).signal_sse
            if callable(signal):
                signal()
            receipt_reminder_sent = True
        if expected_set and elapsed >= receipt_grace_deadline:
            available = broker.available_call_ids() & expected_set
            unresolved = expected_set - available
            checked_at = time.time()
            if elapsed >= preflight_deadline:
                failed = _preflight_failed_call_ids(state, unresolved) - _execution_receipt_call_ids(state, unresolved)
                if failed:
                    settle_unclaimed(state, broker, failed, wait_ref)
                    available = broker.available_call_ids() & expected_set
                    unresolved = expected_set - available
            acknowledged = _execution_receipt_call_ids(state, unresolved)
            missing_receipts = [
                call_id for call_id in expected_order if call_id in unresolved - acknowledged
            ]
            if missing_receipts:
                dispatch_received = _dispatch_receipt_call_ids(state, set(missing_receipts))
                preflight_stalled = len(dispatch_received) == len(missing_receipts)
                # A missing claim cannot shorten a running sibling's result deadline.
                if not acknowledged and (not preflight_stalled or elapsed >= preflight_deadline):
                    timeout_source = (
                        "server_remote_tool_preflight_deadline" if preflight_stalled
                        else "server_remote_tool_receipt_deadline"
                    )
                    classification = "no_execution_receipt"
                    timeout_deadline = (
                        preflight_deadline if preflight_stalled else receipt_grace_deadline
                    )
                    from tars.agentic.objective.objective_result_fence import receipt_owner
                    from tars.agentic.tools.remote_tool_deadline import resolve_remote_tool_deadline

                    receipt_owner(state)["_remote_tool_wait_checked_at"] = checked_at
                    ready = resolve_remote_tool_deadline(
                        state, broker, expected_order, wait_ref,
                        deadline_s=timeout_deadline,
                        timeout_source=timeout_source,
                        classification=classification, unclaimed_only=True,
                    )
                    if ready is not None:
                        return ready

        now = time.monotonic()
        if expected_order and now - last_progress_at >= 30.0:
            available = broker.available_call_ids() & expected_set
            missing = [call_id for call_id in expected_order if call_id not in available]
            if missing:
                _emit_tool_wait_progress(
                    state,
                    missing=missing,
                    completed=len(available),
                    total=len(expected_order),
                    waited_s=now - started,
                )
                record_remote_tool_wait_progress(
                    state,
                    turn_id=state.get("_current_turn_id")
                    if isinstance(state.get("_current_turn_id"), int)
                    else None,
                    missing_call_ids=missing,
                    waited_s=now - started,
                )
                last_progress_at = now

        wait_s = min(remaining, 1.0)
        if expected_order:
            remote_results = broker.wait_for(expected_order, timeout=wait_s)
            if remote_results is None:
                continue
            require_remote_tool_dispatch(state)
            drain_inbox_results(state, expected_order)
            remove_completed_pending_tool_calls(state, remote_results)
            return remote_results

        try:
            remote_results = broker.get(timeout=wait_s)
            require_remote_tool_dispatch(state)
            return remote_results
        except queue.Empty:
            continue
