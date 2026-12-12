"""Policy helpers for Responses API chaining state.

Pinned interactive sessions retain a compatible provider response across turns and
submit only the next user message. Local authoritative replay remains the
recovery path when the provider rejects that continuity.
"""

from __future__ import annotations

import logging
import os
import time
from enum import StrEnum
from typing import Any

from tars import model_provider
from tars.agentic.context.response_chain_qwen import connection_fingerprint, response_expired
from tars.agentic.context.response_chain_tracking import (
    record_chain_failure as _record_response_chain_failure,
)
from tars.agentic.context.response_chain_tracking import (
    record_collected_tool_outputs,
)
from tars.agentic.objective.objective_chain_revision import (
    can_refresh_objective_projection,
    objective_revision_changed,
)

_log = logging.getLogger("tars.agentic.context.response_chaining")


class ResponseChainingMode(StrEnum):
    OFF = "off"
    OBSERVE = "observe"
    INTRA_TURN = "intra_turn"
    CROSS_TURN = "cross_turn"


class ChainResetReason(StrEnum):
    DISABLED = "disabled"
    TURN_START = "turn_start"
    STREAM_TIMEOUT = "stream_timeout"
    BAD_REQUEST = "bad_request"
    PROVIDER_RETRY = "provider_retry"
    TOOL_CALL_ID_MISMATCH = "tool_call_id_mismatch"
    PREVIOUS_RESPONSE_NOT_FOUND = "previous_response_not_found"
    PENDING_REMOTE_TOOL_BATCH = "pending_remote_tool_batch"
    RESTART_RESUME = "restart_resume"
    SUPERSEDED = "superseded"
    PRESSURE_BUDGET_CHANGED = "pressure_budget_changed"
    PROVIDER_CONTEXT_PRESSURE = "provider_context_pressure"
    MALFORMED_TOOL_CALL = "malformed_tool_call"
    EMPTY_RESPONSE = "empty_response"
    MODEL_CHANGED = "model_changed"
    PROVIDER_CONNECTION_CHANGED = "provider_connection_changed"
    PROVIDER_RESPONSE_EXPIRED = "provider_response_expired"
    OBJECTIVE_CHANGED = "objective_changed"
    SERVER_REVIEW_SNAPSHOT = "server_review_snapshot"
    MISSING_NEXT_ACTION = "missing_next_action"
    PRIMARY_PROGRESS = "primary_progress"
    USER_STEERING = "user_steering"
    FORK = "fork"
    AUTO_DISABLED = "auto_disabled"


_RESPONSE_CHAIN_CONTEXT_WINDOW_TOKENS_FALLBACK = 200_000
_RESPONSE_CHAIN_CONTEXT_WINDOW_FRACTION_DEFAULT = 0.70


def _positive_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _response_chain_pressure_fraction() -> float:
    raw = (os.environ.get("TARS_RESPONSE_CHAIN_CONTEXT_WINDOW_FRACTION") or "").strip()
    if not raw:
        return _RESPONSE_CHAIN_CONTEXT_WINDOW_FRACTION_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        return _RESPONSE_CHAIN_CONTEXT_WINDOW_FRACTION_DEFAULT
    return min(0.95, max(0.10, value))


def _response_chain_context_window_tokens(model: str | None) -> int:
    env_tokens = _positive_int(os.environ.get("TARS_RESPONSE_CHAIN_CONTEXT_WINDOW_TOKENS"))
    if env_tokens:
        return env_tokens
    del model
    return _RESPONSE_CHAIN_CONTEXT_WINDOW_TOKENS_FALLBACK


def _latest_actual_input_tokens(
    state: dict[str, Any], *, current_turn_id: int | None
) -> int:
    records = state.get("_context_inspector")
    if not isinstance(records, list):
        records = []
    for record in reversed(records):
        if not isinstance(record, dict):
            continue
        record_turn_id = record.get("turn_id")
        if current_turn_id is not None and record_turn_id not in (None, current_turn_id):
            continue
        tokens = _positive_int(record.get("actual_input_tokens") or record.get("input_tokens"))
        if tokens:
            return tokens
    info = state.get("_response_chaining") or {}
    return _positive_int(info.get("candidate_input_tokens")) if isinstance(info, dict) else 0


def _provider_context_under_pressure(
    state: dict[str, Any], *, current_turn_id: int | None, current_model: str | None,
    additional_input_chars: int = 0,
) -> bool:
    from tars.agentic.context.replay_evidence import requested_evidence_context

    actual_tokens = _latest_actual_input_tokens(state, current_turn_id=current_turn_id)
    candidate = state.get("_response_chaining")
    if isinstance(candidate, dict) and candidate.get("candidate_response_id"):
        actual_tokens += _positive_int(candidate.get("candidate_output_tokens"))
    # Requested archives are appended to chained input, not part of prior usage.
    actual_tokens += (len(requested_evidence_context(state)) + 3) // 4
    actual_tokens += (max(0, additional_input_chars) + 3) // 4
    if not actual_tokens:
        return False
    runtime = state.get("_active_model_runtime")
    runtime_model = runtime.get("model") if isinstance(runtime, dict) else None
    model = current_model or runtime_model or state.get("_agentic_model")
    window_tokens = _response_chain_context_window_tokens(str(model or ""))
    threshold = max(1, int(window_tokens * _response_chain_pressure_fraction()))
    return actual_tokens >= threshold


def response_chaining_mode(env: dict[str, str] | None = None) -> ResponseChainingMode:
    values = os.environ if env is None else env
    raw = (
        values.get("TARS_RESPONSES_CHAINING_MODE") or ResponseChainingMode.CROSS_TURN
    ).strip().lower()
    aliases = {
        "0": ResponseChainingMode.OFF,
        "false": ResponseChainingMode.OFF,
        "no": ResponseChainingMode.OFF,
        "1": ResponseChainingMode.CROSS_TURN,
        "true": ResponseChainingMode.CROSS_TURN,
        "yes": ResponseChainingMode.CROSS_TURN,
        "intra-turn": ResponseChainingMode.INTRA_TURN,
        "intraturn": ResponseChainingMode.INTRA_TURN,
        "cross-turn": ResponseChainingMode.CROSS_TURN,
        "crossturn": ResponseChainingMode.CROSS_TURN,
    }
    if raw in aliases:
        return aliases[raw]
    try:
        return ResponseChainingMode(raw)
    except ValueError:
        return ResponseChainingMode.OFF


def response_chaining_enabled(env: dict[str, str] | None = None) -> bool:
    return response_chaining_mode(env) is not ResponseChainingMode.OFF


def reset_response_chain_candidate(
    state: dict[str, Any],
    *,
    reason: ChainResetReason,
    mode: ResponseChainingMode | None = None,
) -> None:
    selected = mode or response_chaining_mode()
    if selected is ResponseChainingMode.OFF:
        state.pop("_response_chaining", None)
        state.pop("_response_chaining_disabled", None)
        return
    if reason is ChainResetReason.PENDING_REMOTE_TOOL_BATCH:
        # Pending outputs are a temporary eligibility condition, not a provider
        # continuity failure. Keep the candidate so the same chain can resume as
        # soon as its required call IDs are satisfied.
        return
    if reason is ChainResetReason.TURN_START:
        # A pinned session may continue its prior completed provider response
        # on the next user message. Other modes remain strictly intra-turn.
        state.pop("_response_chaining_disabled", None)
        if selected is ResponseChainingMode.CROSS_TURN:
            prior_state = state.get("_response_chaining") or {}
            if not isinstance(prior_state, dict):
                prior_state = {}
        else:
            prior_state = {}
    else:
        prior_state = state.get("_response_chaining") or {}
    if reason is ChainResetReason.TURN_START and selected is ResponseChainingMode.CROSS_TURN:
        # Preserve the compatible completed response across an ordinary pinned
        # user-turn boundary; do not leave a reset reason that would disqualify it.
        state["_response_chaining"] = {**prior_state, "mode": selected.value}
        return
    state["_response_chaining"] = {
        **prior_state,
        "mode": selected.value,
        "candidate_response_id": None,
        "last_reset_reason": reason.value,
    }


def disable_response_chaining_for_session(
    state: dict[str, Any],
    *,
    reason: ChainResetReason,
    mode: ResponseChainingMode | None = None,
    failure_detail: str = "",
    iteration: int | None = None,
) -> None:
    """Suspend provider chaining until one local replay establishes a fresh root.

    Local replay remains authoritative. A successful replay response becomes a
    new candidate for the rest of the active turn, while the concrete provider
    continuity failure is retained for exports.
    """
    selected = mode or response_chaining_mode()
    state["_response_chaining_disabled"] = True
    info = {
        **(state.get("_response_chaining") or {}),
        "mode": selected.value,
        "candidate_response_id": None,
        "last_reset_reason": reason.value,
        "disabled": True,
    }
    state["_response_chaining"] = _record_response_chain_failure(
        info,
        reason=reason,
        failure_detail=failure_detail,
        iteration=iteration,
    )


def recover_response_chain_after_model_handoff(
    state: dict[str, Any],
    *,
    from_model: str | None,
    to_model: str | None,
    mode: ResponseChainingMode | None = None,
) -> bool:
    """Reset provider-only continuity after a model swap without losing cause.

    The first call on the new model uses local replay. A response produced by
    that call can become a fresh candidate, even when the previous provider
    chain was disabled on the old model.
    """
    selected = mode or response_chaining_mode()
    if selected is ResponseChainingMode.OFF:
        return False
    previous = str(from_model or "").strip()
    current = str(to_model or "").strip()
    if not previous or not current or previous == current:
        return False
    info = state.get("_response_chaining") or {}
    if not isinstance(info, dict):
        info = {}
    was_disabled = bool(state.pop("_response_chaining_disabled", False))
    handoff = {
        "from_model": previous,
        "to_model": current,
        "recovered_disabled_chain": was_disabled,
    }
    failure = info.get("continuity_failure")
    if isinstance(failure, dict):
        handoff["prior_failure_reason"] = str(failure.get("reason") or "")
    state["_response_chaining"] = {
        **info,
        "mode": selected.value,
        "candidate_response_id": None,
        "required_tool_call_ids": [],
        "satisfied_tool_call_ids": [],
        "last_reset_reason": ChainResetReason.MODEL_CHANGED.value,
        "disabled": False,
        "handoff_reset": handoff,
    }
    return was_disabled


def record_response_chain_candidate(
    state: dict[str, Any],
    *,
    response_id: str | None,
    turn_id: int | None,
    iteration: int,
    model: str | None = None,
    tool_call_ids: list[str] | None = None,
    output_tokens: int = 0,
    mode: ResponseChainingMode | None = None,
) -> None:
    selected = mode or response_chaining_mode()
    if selected is ResponseChainingMode.OFF or not response_id:
        return
    info = state.get("_response_chaining") or {}
    if not isinstance(info, dict):
        info = {}
    was_disabled = bool(state.pop("_response_chaining_disabled", False))
    recovery: dict[str, Any] = {}
    if was_disabled:
        # A successful locally replayed response has its own provider id. Use it
        # as a fresh chain root instead of leaving the rest of the turn in
        # full-replay mode after an earlier continuity failure.
        recovery = {"iteration": iteration, "response_id": str(response_id)}
        failure = info.get("continuity_failure")
        if isinstance(failure, dict):
            recovery["prior_failure_reason"] = str(failure.get("reason") or "")
        recoveries = [
            item for item in info.get("continuity_recoveries") or [] if isinstance(item, dict)
        ]
        recoveries.append(recovery)
        info["continuity_recoveries"] = recoveries[-8:]
    qwen = bool(model and model.startswith("qwencloud/"))
    state["_response_chaining"] = {
        **info,
        "mode": selected.value,
        "candidate_response_id": str(response_id),
        "candidate_connection_fingerprint": (
            connection_fingerprint(state, model) if qwen else None
        ),
        "candidate_recorded_at": time.time() if qwen else None,
        "candidate_turn_id": turn_id,
        "candidate_iteration": iteration,
        "candidate_model": model or "",
        "candidate_input_tokens": _latest_actual_input_tokens(state, current_turn_id=turn_id),
        "candidate_output_tokens": max(0, output_tokens),
        "required_tool_call_ids": list(tool_call_ids or []),
        "satisfied_tool_call_ids": [], "collected_tool_call_ids": [],
        "submitted_tool_call_ids": [],
        "terminal_output": None,
        "last_reset_reason": "",
        "disabled": False,
    }


def record_response_chain_tool_outputs(
    state: dict[str, Any],
    *,
    tool_call_ids: list[str],
    mode: ResponseChainingMode | None = None,
) -> None:
    selected = mode or response_chaining_mode()
    if selected is ResponseChainingMode.OFF or state.get("_response_chaining_disabled"):
        return
    info = state.get("_response_chaining")
    if not isinstance(info, dict):
        return
    record_collected_tool_outputs(state, tool_call_ids)


def response_chain_candidate(
    state: dict[str, Any],
    *,
    current_turn_id: int | None,
    current_model: str | None = None,
    mode: ResponseChainingMode | None = None,
    additional_input_chars: int = 0,
) -> tuple[str | None, ChainResetReason | None]:
    """Return a safe `previous_response_id` candidate, or a reset reason.

    This is a pure eligibility check. It never mutates state and never sends the
    id. Later integration can call this immediately before an LLM request.
    """
    selected = mode or response_chaining_mode()
    if state.get("_response_chaining_disabled"):
        return None, ChainResetReason.AUTO_DISABLED
    if selected not in (ResponseChainingMode.INTRA_TURN, ResponseChainingMode.CROSS_TURN):
        return None, ChainResetReason.DISABLED
    if current_model and not model_provider.supports_response_chaining(current_model):
        return None, ChainResetReason.DISABLED
    if selected is ResponseChainingMode.CROSS_TURN and not state.get("_session_model"):
        # Legacy dynamically routed sessions cannot safely assume provider and
        # model continuity across an ordinary user-turn boundary.
        return None, ChainResetReason.DISABLED

    info = state.get("_response_chaining") or {}
    if not isinstance(info, dict):
        return None, ChainResetReason.DISABLED
    last_reset_reason = info.get("last_reset_reason")
    if last_reset_reason:
        try:
            reset_reason = ChainResetReason(str(last_reset_reason))
        except ValueError:
            return None, ChainResetReason.DISABLED
        # Older persisted active-turn state may contain this transient reason.
        # Re-evaluate the call-ID readiness below instead of keeping it sticky.
        if reset_reason is not ChainResetReason.PENDING_REMOTE_TOOL_BATCH:
            return None, reset_reason
    candidate = info.get("candidate_response_id")
    if not isinstance(candidate, str) or not candidate:
        return None, ChainResetReason.TURN_START
    payload = info.get("instruction_payload")
    if objective_revision_changed(state, info) and (
        info.get("candidate_turn_id") != current_turn_id
        or isinstance(payload, dict) and payload.get("objective_projection_in_chain") is True
    ) and not can_refresh_objective_projection(state, info):
        return None, ChainResetReason.OBJECTIVE_CHANGED
    if (
        selected is ResponseChainingMode.INTRA_TURN
        and info.get("candidate_turn_id") != current_turn_id
    ):
        return None, ChainResetReason.TURN_START
    candidate_model = info.get("candidate_model") or ""
    if candidate_model and current_model and candidate_model != current_model:
        return None, ChainResetReason.MODEL_CHANGED
    if current_model and current_model.startswith("qwencloud/"):
        if response_expired(info.get("candidate_recorded_at")):
            return None, ChainResetReason.PROVIDER_RESPONSE_EXPIRED
        if info.get("candidate_connection_fingerprint") != connection_fingerprint(
            state, current_model,
        ):
            return None, ChainResetReason.PROVIDER_CONNECTION_CHANGED
    if state.get("_restart_resume_mode"):
        return None, ChainResetReason.RESTART_RESUME
    if state.get("_stream_timeout_replay_budget") or state.get("_context_pressure_replay_budget"):
        return None, ChainResetReason.PRESSURE_BUDGET_CHANGED
    if _provider_context_under_pressure(
        state,
        current_turn_id=current_turn_id,
        current_model=current_model,
        additional_input_chars=additional_input_chars,
    ):
        return None, ChainResetReason.PROVIDER_CONTEXT_PRESSURE
    required = {str(item) for item in (info.get("required_tool_call_ids") or []) if str(item)}
    collected = set(map(str, info.get("collected_tool_call_ids")
                        or info.get("satisfied_tool_call_ids") or []))
    unresolved = required - collected
    if unresolved:
        # Background subagents share the session outbox but do not belong to the
        # parent response candidate. Only that candidate's own unresolved call
        # IDs can block provider continuity.
        return None, ChainResetReason.PENDING_REMOTE_TOOL_BATCH
    return candidate, None


def record_response_chain_use(
    state: dict[str, Any],
    *,
    response_id: str,
    iteration: int,
    mode: ResponseChainingMode | None = None,
) -> None:
    selected = mode or response_chaining_mode()
    if selected not in (ResponseChainingMode.INTRA_TURN, ResponseChainingMode.CROSS_TURN):
        return
    if state.get("_response_chaining_disabled"):
        return
    info = state.get("_response_chaining")
    if not isinstance(info, dict):
        return
    info["last_used_response_id"] = str(response_id)
    info["last_used_iteration"] = iteration
    info["used_count"] = int(info.get("used_count") or 0) + 1
    state["_response_chaining"] = info


def _turn_chain_telemetry_bucket(state: dict[str, Any], turn_id: Any) -> dict[str, Any]:
    telemetry = state.get("_turn_chain_telemetry")
    turn_uid = state.get("_current_turn_uid")
    if (not isinstance(telemetry, dict) or telemetry.get("turn_id") != turn_id
            or telemetry.get("turn_uid") != turn_uid):
        telemetry = {
            "turn_id": turn_id,
            "turn_uid": turn_uid,
            "llm_calls": 0,
            "chained_calls": 0,
            "full_replay_calls": 0,
            "skip_reasons": {},
            "events": [],
        }
        state["_turn_chain_telemetry"] = telemetry
    skip_reasons = telemetry.get("skip_reasons")
    if not isinstance(skip_reasons, dict):
        skip_reasons = {}
        telemetry["skip_reasons"] = skip_reasons
    events = telemetry.get("events")
    if not isinstance(events, list):
        events = []
        telemetry["events"] = events
    return telemetry


def reset_turn_chain_telemetry(state: dict[str, Any]) -> None:
    state.pop("_turn_chain_telemetry", None)


def mark_restarted_turn_chain_telemetry(state: dict[str, Any]) -> None:
    telemetry = _turn_chain_telemetry_bucket(state, state.get("_current_turn_id"))
    telemetry["includes_restart"] = True


def record_chain_call_telemetry(
    state: dict[str, Any],
    *,
    turn_id: Any,
    iteration: int,
    attempt: int,
    chained: bool,
    next_input: str,
    skip_reason: ChainResetReason | str | None,
    previous_response_id: str | None = None,
) -> dict[str, Any]:
    """Record one LLM-call chain decision for export and hit-rate analysis.

    Keeps a compact turn rollup plus a bounded event list so a session export
    answers: did `previous_response_id` stay up, and if not, why?
    """
    reason_text = ""
    if isinstance(skip_reason, ChainResetReason):
        reason_text = skip_reason.value
    elif skip_reason:
        reason_text = str(skip_reason)
    if chained:
        reason_text = ""

    event = {
        "iteration": iteration,
        "attempt": attempt,
        "chained": bool(chained),
        "next_input": str(next_input or ""),
        "skip_reason": reason_text,
        "previous_response_id": str(previous_response_id or ""),
    }
    if isinstance(turn_id, int):
        event["turn_id"] = turn_id

    telemetry = _turn_chain_telemetry_bucket(state, turn_id)
    telemetry["llm_calls"] = int(telemetry.get("llm_calls") or 0) + 1
    if chained:
        telemetry["chained_calls"] = int(telemetry.get("chained_calls") or 0) + 1
    else:
        telemetry["full_replay_calls"] = int(telemetry.get("full_replay_calls") or 0) + 1
        if reason_text:
            skip_reasons = telemetry["skip_reasons"]
            skip_reasons[reason_text] = int(skip_reasons.get(reason_text) or 0) + 1

    events: list[Any] = telemetry["events"]
    events.append(event)
    if len(events) > 200:
        del events[:-200]

    llm_calls = int(telemetry["llm_calls"])
    chained_calls = int(telemetry["chained_calls"])
    telemetry["chain_hit_pct"] = (
        int(round(100.0 * chained_calls / llm_calls)) if llm_calls else 0
    )

    if isinstance(turn_id, int):
        by_turn = state.setdefault("_turn_chain_telemetry_by_turn", {})
        if isinstance(by_turn, dict):
            by_turn[str(turn_id)] = {
                "turn_id": turn_id,
                "turn_uid": telemetry["turn_uid"],
                "includes_restart": bool(telemetry.get("includes_restart")),
                "llm_calls": telemetry["llm_calls"],
                "chained_calls": telemetry["chained_calls"],
                "full_replay_calls": telemetry["full_replay_calls"],
                "chain_hit_pct": telemetry["chain_hit_pct"],
                "skip_reasons": dict(telemetry["skip_reasons"]),
                "events": list(events),
            }

    _log.info(
        "chain telemetry turn=%s iter=%d attempt=%d chained=%s next_input=%s skip=%s hit_pct=%s",
        turn_id,
        iteration,
        attempt,
        chained,
        next_input,
        reason_text or "-",
        telemetry["chain_hit_pct"],
    )
    return event


__all__ = [
    "ChainResetReason",
    "ResponseChainingMode",
    "disable_response_chaining_for_session",
    "recover_response_chain_after_model_handoff",
    "record_chain_call_telemetry",
    "record_response_chain_candidate",
    "record_response_chain_tool_outputs",
    "record_response_chain_use",
    "reset_turn_chain_telemetry",
    "response_chain_candidate",
    "response_chaining_enabled",
    "response_chaining_mode",
    "reset_response_chain_candidate",
]
