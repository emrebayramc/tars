"""Immutable per-call usage ledger entries and UTC-day summaries."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from tars.agentic.usage.usage_state import USAGE_LOCK
from tars.configured_pricing import configured_model_pricing
from tars.model_pricing import model_price_overrides

_subagent_call: ContextVar[dict[str, Any] | None] = ContextVar(
    "subagent_usage_call", default=None
)


@contextmanager
def subagent_usage_call(
    *, task_id: str, turn_id: int | None, subagent_type: str,
    child_iteration: int, call_purpose: str, attempt: int,
):
    """Attach call-local attribution before the usage checkpoint, never on shared state."""
    token = _subagent_call.set({
        "task_id": task_id, "turn_id": turn_id, "subagent_type": subagent_type,
        "child_iteration": child_iteration, "call_purpose": call_purpose, "attempt": attempt,
    })
    try:
        yield
    finally:
        _subagent_call.reset(token)


@contextmanager
def exploration_usage_call(
    *, task_id: str, turn_id: int | None, child_iteration: int,
    call_purpose: Literal["exploration", "forced_summary"], attempt: int,
):
    with subagent_usage_call(
        task_id=task_id, turn_id=turn_id, subagent_type="explore",
        child_iteration=child_iteration, call_purpose=call_purpose, attempt=attempt,
    ):
        yield


def _tariff(model: str) -> dict[str, Any]:
    """Identify the exact local override, or explicitly retain provider uncertainty."""
    rates = model_price_overrides().get(model)
    if rates is None:
        return {"kind": "provider_unresolved", "identity": f"provider:{model}:unresolved"}
    exact_rates = {key: rates[key] for key in sorted(rates)}
    encoded = json.dumps(exact_rates, sort_keys=True, separators=(",", ":"), allow_nan=False)
    configured = configured_model_pricing().get(model)
    return {
        "kind": "configured_model_price" if configured is not None else "model_price_override",
        "identity": f"override:sha256:{hashlib.sha256(encoded.encode()).hexdigest()}",
        "rates": exact_rates,
        **({"source": configured["source"]} if configured is not None else {}),
    }


def append_usage_call(
    state: dict[str, Any],
    *,
    model: str,
    category: str,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    reasoning_tokens: int,
    estimated_cost_usd: float | None,
    timestamp: dt.datetime | None = None,
    turn_id: int | None = None,
) -> dict[str, Any]:
    """Append a durable call record after cost calculation and before checkpointing."""
    now = timestamp or dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.UTC)
    runtime = state.get("_active_model_runtime")
    deployment = (runtime.get("deployment") if isinstance(runtime, dict)
                  and runtime.get("model") == model else None)
    call = {
        "call_id": str(uuid.uuid4()),
        "recorded_at": now.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
        "turn_id": turn_id if turn_id is not None else state.get("_current_turn_id"),
        "model": model,
        "deployment": str(deployment or model),
        "category": category,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "estimated_cost_usd": estimated_cost_usd,
        "tariff": _tariff(model),
    }
    attribution = _subagent_call.get()
    if attribution is not None:
        call.update(attribution)
    state.setdefault("_usage_calls", []).append(call)
    return call


def link_inspector_call(
    state: dict[str, Any], call: dict[str, Any] | None, iteration: int, attempt: int
) -> None:
    """Give both projections the same durable identity without timestamp guessing."""
    if call is None:
        return
    with USAGE_LOCK:
        updated = {**call, "iteration": iteration, "attempt": attempt}
        calls = state.get("_usage_calls")
        if isinstance(calls, list):
            for index in range(len(calls) - 1, -1, -1):
                if calls[index] is call:
                    calls[index] = updated
                    break
        for record in reversed(state.get("_context_inspector") or []):
            if (record.get("turn_id") == call["turn_id"]
                    and record.get("iteration") == iteration and record.get("attempt") == attempt):
                record.update(call_id=call["call_id"], tariff=call["tariff"],
                              deployment=call["deployment"])
                return
