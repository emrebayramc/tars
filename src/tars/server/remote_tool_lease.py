"""Backend-owned execution leases and result-only grants for reclaimed calls."""

from __future__ import annotations

import time
import uuid
from typing import Any

from tars.agentic.tools.tool_timeout import timeout_seconds_for_args
from tars.server.remote_tool_receipt_grant import (
    default_delivery_grant,
    delivery_paths,
    grant_receipt_delivery,
    owns_default_delivery,
    receipt_binding,
    receipt_proof_identity,
    valid_receipt_proof,
)

_REMOTE_TOOL_LEASE_GRACE_S = 60
_REMOTE_TOOL_LEASE_MIN_S = 90
DEFAULT_REMOTE_TOOL_LEASE_SECONDS = _REMOTE_TOOL_LEASE_MIN_S


def _pending_call_ids(state: dict[str, Any]) -> set[str]:
    pending = state.get("_tool_calls_pending")
    if not isinstance(pending, list):
        return set()
    return {
        str(call.get("call_id") or "")
        for batch in pending
        if isinstance(batch, list)
        for call in batch
        if isinstance(call, dict) and str(call.get("call_id") or "")
    }


def _pending_call_lookup(state: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    pending = state.get("_tool_calls_pending")
    if not isinstance(pending, list):
        return {}
    lookup: dict[str, tuple[str, dict[str, Any]]] = {}
    for batch in pending:
        if not isinstance(batch, list):
            continue
        for call in batch:
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("call_id") or "")
            if not call_id:
                continue
            name = str(call.get("name") or "")
            args = call.get("args")
            lookup[call_id] = (name, args if isinstance(args, dict) else {})
    return lookup


def lease_seconds_for_call_ids(state: dict[str, Any], call_ids: list[str]) -> int:
    lookup = _pending_call_lookup(state)
    timeouts: list[float] = []
    for call_id in dict.fromkeys(call_ids):
        name_args = lookup.get(call_id)
        if name_args is None:
            continue
        name, args = name_args
        timeouts.append(timeout_seconds_for_args(name, args))
    if not timeouts:
        return DEFAULT_REMOTE_TOOL_LEASE_SECONDS
    return int(max(max(timeouts) + _REMOTE_TOOL_LEASE_GRACE_S, _REMOTE_TOOL_LEASE_MIN_S))


def _leases(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    leases = state.get("_remote_tool_leases")
    if not isinstance(leases, dict):
        leases = {}
        state["_remote_tool_leases"] = leases
    return leases


def claim_remote_tool_leases(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    call_ids: list[str],
    executor_id: str,
    now: float | None = None,
    lease_seconds: int | None = None,
    executor_context_id: str | None = None,
    supports_result_replay: bool = False,
    supports_default_receipts: bool = False,
    delivery_only: bool = False,
    receipt_local_paths: str | None = None,
    claim_id: str | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Atomically claim pending calls for one executor or renew its claims."""
    from tars.execution_policy import policy_for_state
    from tars.server.repository_context import executor_context, remote_execution_descriptor

    current_turn_id = state.get("_current_turn_id")
    if not isinstance(turn_id, int) or turn_id != current_turn_id:
        return {}, list(dict.fromkeys(call_ids))
    timestamp = time.time() if now is None else now
    effective_lease_seconds = (
        lease_seconds
        if isinstance(lease_seconds, int) and lease_seconds > 0
        else lease_seconds_for_call_ids(state, call_ids)
    )
    expires_at = timestamp + effective_lease_seconds
    pending = _pending_call_ids(state)
    leases = _leases(state)
    calls = ((state.get("_remote_tool_execution_by_turn") or {}).get(str(turn_id)) or {}).get("calls") or {}
    granted: dict[str, dict[str, Any]] = {}
    busy: list[str] = []
    configured = policy_for_state(state).configured
    context = executor_context(state, executor_context_id, executor_id=executor_id, now=timestamp) if (
        configured and executor_context_id
    ) else None
    for call_id in dict.fromkeys(call_ids):
        if not call_id or call_id not in pending:
            continue
        existing = leases.get(call_id)
        call = calls.get(call_id)
        if call and call.get("status") == "not_executed":
            continue
        already_claimed = (
            isinstance(existing, dict) and existing.get("turn_id") == turn_id
            or isinstance(call, dict) and call.get("execution_receipt_at") is not None
        )
        if not supports_result_replay and (
            isinstance(existing, dict) and existing.get("supports_result_replay")
            or isinstance(call, dict) and call.get("supports_result_replay")
        ):
            busy.append(call_id)
            continue
        same_attempt = bool(
            claim_id and existing and existing.get("claim_id") == claim_id
            and existing.get("executor_id") == executor_id and existing.get("turn_id") == turn_id
            and existing.get("claim_expires_at", 0) > timestamp
            and existing.get("expires_at", 0) > timestamp
            and (not configured or existing.get("context_id") == executor_context_id)
        )
        replay = already_claimed and supports_result_replay and (delivery_only or not same_attempt)
        default_identity = (
            (existing or {}).get("default_receipt_identity") or (call or {}).get("default_receipt_identity")
        )
        negotiated_default = supports_result_replay and supports_default_receipts and bool(claim_id)
        if default_identity and (configured or not negotiated_default):
            busy.append(call_id)
            continue
        if replay and default_identity:
            lease = existing if existing is not None else {"turn_id": turn_id}
            granted[call_id] = default_delivery_grant(lease, default_identity, expires_at)
            leases[call_id] = lease
            continue
        binding = (existing or {}).get("receipt_binding") or (call or {}).get("receipt_binding")
        if binding and not configured:
            busy.append(call_id)
            continue
        if configured and already_claimed and (delivery_only or not same_attempt):
            # Reclaiming never reveals an execution token or replaces its owner.
            lease = existing if existing is not None else {"turn_id": turn_id}
            grant = grant_receipt_delivery(
                state, call_id, receipt_local_paths, lease, binding, expires_at, timestamp,
            ) if replay and claim_id else None
            if grant:
                leases[call_id] = lease
                granted[call_id] = grant
            else:
                busy.append(call_id)
            continue
        if delivery_only:
            busy.append(call_id)
            continue
        descriptor = None
        if configured:
            descriptor = remote_execution_descriptor(
                state, call_id, context_id=executor_context_id or "",
                executor_id=executor_id, expires_at=expires_at, now=timestamp,
            ) if context else None
            if descriptor is None or (existing and existing.get("descriptor_digest") not in {
                None, descriptor["manifest_digest"],
            }):
                busy.append(call_id)
                continue
        if (
            isinstance(existing, dict)
            and existing.get("turn_id") == turn_id
            and isinstance(existing.get("expires_at"), (int, float))
            and existing["expires_at"] > timestamp
            and existing.get("executor_id") != executor_id
        ):
            busy.append(call_id)
            continue
        if not isinstance(existing, dict) or existing.get("executor_id") != executor_id:
            existing = {
                "turn_id": turn_id,
                "executor_id": executor_id,
                "token": uuid.uuid4().hex,
            }
            leases[call_id] = existing
        existing["expires_at"] = expires_at
        if not already_claimed and claim_id:
            existing.update(claim_id=claim_id, claim_expires_at=expires_at)
        receipt_at = existing.get("execution_receipt_at")
        if not isinstance(receipt_at, (int, float)):
            existing["execution_receipt_at"] = timestamp
        if descriptor is not None:
            existing["descriptor_digest"] = descriptor["manifest_digest"]
            existing["context_id"] = descriptor["context_id"]
            if claim_id and not already_claimed:
                existing["receipt_binding"] = receipt_binding(state, context, descriptor, existing["token"])
                if isinstance(call, dict):
                    call["receipt_binding"] = existing["receipt_binding"]
        granted[call_id] = {"token": existing["token"], "expires_at": expires_at}
        if not configured and negotiated_default and not already_claimed:
            default_identity = receipt_proof_identity(existing["token"])
            existing["default_receipt_identity"] = default_identity
            if call is not None:
                call["default_receipt_identity"] = default_identity
        if default_identity:
            granted[call_id]["default_receipt_identity"] = default_identity
        if replay:
            granted[call_id]["result_only"] = True
        if supports_result_replay:
            existing["supports_result_replay"] = True
        if descriptor is not None:
            granted[call_id]["descriptor"] = descriptor

        if isinstance(call, dict):
            if supports_result_replay:
                call["supports_result_replay"] = True
            call["execution_receipt_at"] = existing["execution_receipt_at"]
            call["executor_id"] = executor_id
            call["last_progress_at"] = timestamp
            call["status"] = "execution_acknowledged"
    return granted, busy


def renew_remote_tool_leases(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    lease_tokens: dict[str, str],
    now: float | None = None,
    lease_seconds: int | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Extend unexpired leases only when their current tokens still own pending calls."""
    from tars.execution_policy import policy_for_state
    from tars.server.repository_context import remote_execution_descriptor

    current_turn_id = state.get("_current_turn_id")
    call_ids = list(dict.fromkeys(lease_tokens))
    if not isinstance(turn_id, int) or turn_id != current_turn_id:
        return {}, call_ids
    timestamp = time.time() if now is None else now
    effective_lease_seconds = (
        lease_seconds
        if isinstance(lease_seconds, int) and lease_seconds > 0
        else lease_seconds_for_call_ids(state, call_ids)
    )
    expires_at = timestamp + effective_lease_seconds
    pending = _pending_call_ids(state)
    leases = _leases(state)
    renewed: dict[str, dict[str, Any]] = {}
    rejected: list[str] = []
    for call_id in call_ids:
        lease = leases.get(call_id)
        if lease and lease.get("receipt_binding") and not policy_for_state(state).configured:
            rejected.append(call_id)
            continue
        if call_id in pending and lease and lease.get("turn_id") == turn_id:
            if not policy_for_state(state).configured and owns_default_delivery(
                lease, lease_tokens[call_id], timestamp
            ):
                renewed[call_id] = default_delivery_grant(
                    lease, lease["default_receipt_identity"], expires_at,
                )
                continue
            paths = delivery_paths(state, call_id, lease, lease_tokens[call_id], timestamp)
            if paths:
                grant = grant_receipt_delivery(
                    state, call_id, paths, lease, lease["receipt_binding"], expires_at, timestamp,
                )
                if grant:
                    renewed[call_id] = grant
                else:
                    rejected.append(call_id)
                continue
        if (
            not call_id
            or call_id not in pending
            or not isinstance(lease, dict)
            or lease.get("turn_id") != turn_id
            or lease.get("expires_at", 0) <= timestamp
            or lease.get("token") != lease_tokens.get(call_id)
        ):
            rejected.append(call_id)
            continue
        descriptor = None
        if policy_for_state(state).configured:
            descriptor = remote_execution_descriptor(
                state, call_id, context_id=lease.get("context_id", ""),
                executor_id=lease["executor_id"], expires_at=expires_at, now=timestamp,
            )
            if (descriptor is None
                    or descriptor["manifest_digest"] != lease.get("descriptor_digest")):
                rejected.append(call_id)
                continue
        lease["expires_at"] = expires_at
        renewed[call_id] = {"token": lease["token"], "expires_at": expires_at}
        if descriptor is not None:
            renewed[call_id]["descriptor"] = descriptor
    return renewed, rejected


def validate_and_complete_remote_tool_leases(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    results: list[dict[str, Any]],
    lease_tokens: dict[str, str],
    now: float | None = None,
    consume: bool = True,
) -> list[dict[str, Any]]:
    """Authorize results: enforce token only when an active lease exists."""
    from tars.execution_policy import policy_for_state
    from tars.server.repository_context import remote_execution_descriptor

    timestamp = time.time() if now is None else now
    leases = _leases(state)
    calls = ((state.get("_remote_tool_execution_by_turn") or {}).get(str(turn_id)) or {}).get("calls") or {}
    configured = policy_for_state(state).configured
    accepted: list[dict[str, Any]] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        proof = result.get("delivery_proof")
        if "delivery_proof" in result:
            result = {key: value for key, value in result.items() if key != "delivery_proof"}
        call_id = str(result.get("tool_call_id") or "")
        if not call_id:
            continue
        lease = leases.get(call_id)
        call = calls.get(call_id) or {}
        if call.get("status") == "not_executed":
            continue
        default_identity = (lease or {}).get("default_receipt_identity") or call.get("default_receipt_identity")
        if default_identity:
            token = lease_tokens.get(call_id)
            if configured or not lease or lease.get("turn_id") != turn_id or not token:
                continue
            original = token == lease.get("token") and lease.get("expires_at", 0) > timestamp
            replay = (owns_default_delivery(lease, token, timestamp)
                      and result.get("execution_identity") == default_identity
                      and valid_receipt_proof(proof, default_identity))
            if not (original or replay):
                continue
            if consume:
                leases.pop(call_id, None)
            accepted.append(result)
            continue
        if not configured and (
            (lease or {}).get("receipt_binding") or (calls.get(call_id) or {}).get("receipt_binding")
        ):
            continue
        if configured:
            if (lease and lease.get("turn_id") == turn_id
                    and delivery_paths(state, call_id, lease, lease_tokens.get(call_id), timestamp)):
                if (call_id in _pending_call_ids(state)
                        and result.get("execution_identity") == lease["receipt_binding"]["identity"]
                        and valid_receipt_proof(proof, lease["receipt_binding"]["proof_identity"])):
                    accepted.append(result)
                    if consume:
                        leases.pop(call_id, None)
                continue
            if (not isinstance(lease, dict) or lease.get("turn_id") != turn_id
                    or lease.get("expires_at", 0) <= timestamp
                    or lease.get("token") != lease_tokens.get(call_id)):
                continue
            descriptor = remote_execution_descriptor(
                state, call_id, context_id=lease.get("context_id", ""),
                executor_id=lease["executor_id"], expires_at=lease["expires_at"], now=timestamp,
            )
            if (descriptor is None
                    or descriptor["manifest_digest"] != lease.get("descriptor_digest")):
                continue
        if isinstance(lease, dict):
            active = (
                lease.get("turn_id") == turn_id
                and isinstance(lease.get("expires_at"), (int, float))
                and lease["expires_at"] > timestamp
            )
            if active:
                if lease.get("token") != lease_tokens.get(call_id):
                    continue
            if consume:
                leases.pop(call_id, None)
        accepted.append(result)
    if not leases:
        state.pop("_remote_tool_leases", None)
    return accepted


def consume_committed_remote_tool_leases(
    state: dict[str, Any], *, turn_id: int | None,
    results: list[dict[str, Any]], lease_tokens: dict[str, str],
) -> None:
    leases = state.get("_remote_tool_leases")
    if not isinstance(leases, dict):
        return
    timestamp = time.time()
    for result in results:
        call_id = str(result.get("tool_call_id") or "")
        lease = leases.get(call_id)
        if (isinstance(lease, dict) and lease.get("turn_id") == turn_id
                and (lease.get("token") == lease_tokens.get(call_id)
                     or owns_default_delivery(lease, lease_tokens.get(call_id), timestamp)
                     or ((lease.get("delivery") or {}).get("token") is not None
                         and lease["delivery"]["token"] == lease_tokens.get(call_id))
                     or isinstance(lease.get("expires_at"), (int, float))
                     and lease["expires_at"] <= timestamp)):
            leases.pop(call_id, None)
    if not leases:
        state.pop("_remote_tool_leases", None)
