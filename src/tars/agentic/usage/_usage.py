"""Per-session LLM usage accumulator.

Every successful provider Responses / Chat Completions call is recorded on
`state["_usage"]` keyed by model id. `get_session_usage_stats` exposes the
usage since the previous PR footer checkpoint so it can render a "Prepared by
TARS …" footer at the end of a PR body without making numbers up or charging a
second PR for the whole long-lived session.

Persistence: `_usage` is whitelisted in `session_public_state`, so totals
survive reloads and accumulate over the full session lifetime.
`_usage_pr_checkpoint` stores the cumulative counter values already reported in
the last PR footer.

Cost: accumulated per LLM call. This matters for long-context models whose
prices depend on per-request input size; estimating from session aggregates can
incorrectly trigger long-context surcharges. Only locally configured model
prices are used. Unknown prices are reported as `None` (never fabricated).
"""

from __future__ import annotations

import logging
import math
import re
from copy import deepcopy
from typing import Any, Literal

from tars.agentic.usage.usage_call_ledger import append_usage_call
from tars.agentic.usage.usage_formatting import fmt_cost, fmt_int
from tars.agentic.usage.usage_state import (
    USAGE_LOCK,
    category_usage_records,
    snapshot_usage_for_summary,
)
from tars.model_pricing import model_price_overrides
from tars.telemetry import record_llm_usage_attributes

_log = logging.getLogger(__name__)

_PerModel = dict[str, Any]

_MAX_FINITE_FLOAT = 1e308
_NUMERIC_STRING_RE = re.compile(r"^\s*[+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+]?\d+)?\s*$")
_NEGATIVE_NUMERIC_STRING_RE = re.compile(r"^\s*-")


def _safe_non_negative_float(value: Any, *, cap: float = _MAX_FINITE_FLOAT) -> float:
    """Best-effort non-negative float conversion for persisted session counters.

    Session JSON can contain malformed/legacy numbers; converting giant ints
    directly via float(...) can raise OverflowError. Treat non-numeric values as
    zero and cap extreme values to a finite ceiling so summaries remain renderable.
    """
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, int):
        if value <= 0:
            return 0.0
        if value >= int(cap):
            return cap
        return float(value)
    try:
        parsed = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(parsed):
        if (
            isinstance(value, str)
            and _NUMERIC_STRING_RE.match(value)
            and not _NEGATIVE_NUMERIC_STRING_RE.match(value)
        ):
            return cap
        return 0.0
    if parsed <= 0.0:
        return 0.0
    return min(parsed, cap)


def _cache_hit_pct(cached_tokens: int, input_tokens: int) -> float:
    """Return cache hit percentage with 1 decimal place without float overflow."""
    if input_tokens <= 0:
        return 0.0
    cached = max(0, min(cached_tokens, input_tokens))
    scaled_tenths = (cached * 1000) // input_tokens
    return scaled_tenths / 10.0


_MODEL_PRICE_OVERRIDES = model_price_overrides()


def _empty_record() -> _PerModel:
    return {
        "calls": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "estimated_cost_usd": 0.0,
        "costed_calls": 0,
        "uncosted_calls": 0,
    }


def usage_checkpoint(state: dict[str, Any]) -> dict[str, _PerModel]:
    """Return a deep-copy checkpoint of current cumulative usage counters."""
    with USAGE_LOCK:
        usage = state.get("_usage")
        return deepcopy(usage) if isinstance(usage, dict) else {}


def _numeric_delta(current: Any, prior: Any, *, is_float: bool = False) -> int | float:
    if is_float:
        return max(
            0.0,
            _safe_non_negative_float(current) - _safe_non_negative_float(prior),
        )
    return max(0, int(current or 0) - int(prior or 0))


def usage_since_pr_checkpoint(state: dict[str, Any]) -> dict[str, Any]:
    """Build a lightweight state whose `_usage` is only the unreported PR delta."""
    with USAGE_LOCK:
        current_usage = deepcopy(state.get("_usage"))
        checkpoint = deepcopy(state.get("_usage_pr_checkpoint"))
    if not isinstance(current_usage, dict):
        return {"_usage": {}}
    if not isinstance(checkpoint, dict):
        checkpoint = {}

    delta_usage: dict[str, _PerModel] = {}
    for model, current_rec in current_usage.items():
        if not isinstance(current_rec, dict):
            continue
        prior_rec = checkpoint.get(model) if isinstance(checkpoint.get(model), dict) else {}
        delta = _empty_record()
        delta["calls"] = _numeric_delta(current_rec.get("calls"), prior_rec.get("calls"))
        delta["input_tokens"] = _numeric_delta(
            current_rec.get("input_tokens"),
            prior_rec.get("input_tokens"),
        )
        delta["cached_input_tokens"] = _numeric_delta(
            current_rec.get("cached_input_tokens"),
            prior_rec.get("cached_input_tokens"),
        )
        delta["output_tokens"] = _numeric_delta(
            current_rec.get("output_tokens"),
            prior_rec.get("output_tokens"),
        )
        delta["reasoning_tokens"] = _numeric_delta(
            current_rec.get("reasoning_tokens"),
            prior_rec.get("reasoning_tokens"),
        )
        delta["estimated_cost_usd"] = _numeric_delta(
            current_rec.get("estimated_cost_usd"),
            prior_rec.get("estimated_cost_usd"),
            is_float=True,
        )
        delta["costed_calls"] = _numeric_delta(
            current_rec.get("costed_calls"),
            prior_rec.get("costed_calls"),
        )
        delta["uncosted_calls"] = _numeric_delta(
            current_rec.get("uncosted_calls"),
            prior_rec.get("uncosted_calls"),
        )

        if (
            delta["calls"]
            or delta["input_tokens"]
            or delta["output_tokens"]
            or delta["cached_input_tokens"]
            or delta["reasoning_tokens"]
        ):
            delta_usage[model] = delta
    return {"_usage": delta_usage}


def _override_cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
) -> float | None:
    price = _MODEL_PRICE_OVERRIDES.get(model)
    if price is None:
        return None

    cached = max(0, min(cached_input_tokens, input_tokens))
    uncached = max(0, input_tokens - cached)
    input_multiplier = 1.0
    output_multiplier = 1.0
    threshold = int(price.get("long_context_threshold") or 0)
    if threshold and input_tokens > threshold:
        input_multiplier = float(price.get("long_context_input_multiplier") or 1.0)
        output_multiplier = float(price.get("long_context_output_multiplier") or 1.0)

    input_cost = (
        uncached * float(price["input_cost_per_token"]) * input_multiplier
        + cached * float(price["cache_read_input_token_cost"]) * input_multiplier
    )
    output_cost = output_tokens * float(price["output_cost_per_token"]) * output_multiplier
    return input_cost + output_cost


def _read_responses_shape(usage: Any) -> tuple[int, int, int, int]:
    """Pull (input, cached_input, output, reasoning) from a Responses API usage object.

    Returns 0 for any field absent on the object so the caller can sum
    without checking.
    """
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    cached = 0
    details = getattr(usage, "input_tokens_details", None) or getattr(
        usage, "prompt_tokens_details", None
    )
    if details is not None:
        cached = int(getattr(details, "cached_tokens", 0) or 0)
    reasoning = 0
    out_details = getattr(usage, "output_tokens_details", None)
    if out_details is not None:
        reasoning = int(getattr(out_details, "reasoning_tokens", 0) or 0)
    return input_tokens, cached, output_tokens, reasoning


def _read_completion_shape(usage: Any) -> tuple[int, int, int, int]:
    """Pull (input, cached_input, output, reasoning) from a Chat Completions usage object."""
    input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    cached = 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = int(getattr(details, "cached_tokens", 0) or 0)
    reasoning = 0
    out_details = getattr(usage, "completion_tokens_details", None)
    if out_details is not None:
        reasoning = int(getattr(out_details, "reasoning_tokens", 0) or 0)
    return input_tokens, cached, output_tokens, reasoning


def record_usage(
    state: dict[str, Any],
    *,
    model: str,
    usage: Any,
    category: Literal["agent", "classifier", "auxiliary"] = "agent",
    turn_id: int | None = None,
) -> dict[str, Any] | None:
    """Accumulate token counts and return the durable per-call ledger entry."""
    if usage is None or not model:
        return
    input_tokens, cached, output_tokens, reasoning = _read_responses_shape(usage)
    if input_tokens == 0 and output_tokens == 0:
        input_tokens, cached, output_tokens, reasoning = _read_completion_shape(usage)

    cost = estimate_cost_usd(
        model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
    )
    with USAGE_LOCK:
        rec = state.setdefault("_usage", {}).setdefault(model, _empty_record())
        category_key = {
            "agent": "_agent_usage", "classifier": "_classifier_usage",
        }.get(category)
        category_rec = (
            state.setdefault(category_key, {}).setdefault(model, _empty_record())
            if category_key else None
        )
        targets = (rec, category_rec) if category_rec is not None else (rec,)
        for target in targets:
            target["calls"] += 1
            target["input_tokens"] += input_tokens
            target["cached_input_tokens"] += cached
            target["output_tokens"] += output_tokens
            target["reasoning_tokens"] += reasoning
            if cost is None:
                target["uncosted_calls"] = int(target.get("uncosted_calls", 0) or 0) + 1
            else:
                target["estimated_cost_usd"] = (
                    _safe_non_negative_float(target.get("estimated_cost_usd", 0.0)) + cost
                )
                target["costed_calls"] = int(target.get("costed_calls", 0) or 0) + 1
        state["_usage_version"] = int(state.get("_usage_version") or 0) + 1
        call = append_usage_call(
            state,
            model=model,
            category=category,
            input_tokens=input_tokens,
            cached_input_tokens=cached,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning,
            estimated_cost_usd=cost,
            turn_id=turn_id,
        )
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()

    record_llm_usage_attributes(
        model=model,
        input_tokens=input_tokens,
        cached_input_tokens=cached,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning,
        estimated_cost_usd=cost,
    )
    return call

def estimate_cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
) -> float | None:
    """Return total USD cost for a (model, tokens) tuple, or None if price is unknown.

    NEVER fabricates a number when the model is unknown — caller renders
    'unavailable' in that case.
    """
    if input_tokens == 0 and output_tokens == 0:
        return 0.0
    return _override_cost_usd(
        model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
    )


def _context_inspector_costs_by_model(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Best-effort per-call cost reconstruction for sessions saved before
    `record_usage` persisted call-level costs.

    `_usage` has only aggregates in older sessions. `context_inspector_by_turn`
    stores per-attempt model/input/output/cache fields, so it avoids applying
    long-context surcharges to the whole session aggregate.
    """
    by_model: dict[str, dict[str, Any]] = {}
    source = state.get("_context_inspector_by_turn") or state.get("context_inspector_by_turn")
    entries: list[Any] = []
    if isinstance(source, dict):
        for turn_entries in source.values():
            if isinstance(turn_entries, list):
                entries.extend(turn_entries)
    elif isinstance(state.get("_context_inspector"), list):
        entries.extend(state["_context_inspector"])
    elif isinstance(state.get("context_inspector"), list):
        entries.extend(state["context_inspector"])

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model = entry.get("model")
        if not isinstance(model, str) or not model:
            continue
        input_tokens = int(entry.get("input_tokens") or 0)
        output_tokens = int(entry.get("output_tokens") or 0)
        cached = int(entry.get("cached_input_tokens") or 0)
        if input_tokens == 0 and output_tokens == 0:
            continue
        rec = by_model.setdefault(model, {"calls": 0, "cost": 0.0, "unknown": False})
        rec["calls"] += 1
        cost = estimate_cost_usd(
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached,
        )
        if cost is None:
            rec["unknown"] = True
        else:
            rec["cost"] += cost
    return by_model


def _recorded_cost_usd(
    model: str,
    rec: _PerModel,
    *,
    reconstructed: dict[str, dict[str, Any]],
) -> float | None:
    costed_calls = int(rec.get("costed_calls", 0) or 0)
    uncosted_calls = int(rec.get("uncosted_calls", 0) or 0)
    if costed_calls or uncosted_calls:
        if uncosted_calls:
            return None
        return _safe_non_negative_float(rec.get("estimated_cost_usd", 0.0))

    rebuilt = reconstructed.get(model)
    if rebuilt and rebuilt.get("calls") == rec.get("calls"):
        if rebuilt.get("unknown"):
            return None
        return _safe_non_negative_float(rebuilt.get("cost", 0.0))

    return estimate_cost_usd(
        model,
        input_tokens=rec["input_tokens"],
        output_tokens=rec["output_tokens"],
        cached_input_tokens=rec["cached_input_tokens"],
    )


def usage_payload(state: dict[str, Any]) -> dict[str, Any]:
    state = {**state, **snapshot_usage_for_summary(state)}
    snapshot = _summarize_usage_snapshot(state)
    return {
        "version": int(state.get("_usage_version") or 0),
        "by_model": snapshot["by_model"],
        "totals": snapshot["totals"],
        "primary_model": snapshot["primary_model"],
        "classifier": _summarize_usage_snapshot({
            "_usage": category_usage_records(state, "_classifier_usage", "classifier"),
        })["totals"],
        "agent": _summarize_usage_snapshot({
            "_usage": category_usage_records(state, "_agent_usage", "agent"),
        })["totals"],
    }


def summarize_usage(state: dict[str, Any]) -> dict[str, Any]:
    """Snapshot the whole session: per-model breakdown + totals + primary model.

    Primary model = the one with the most output tokens (the "speaker" of the
    session). Falls back to the one with the most calls if all output is 0.
    """
    return _summarize_usage_snapshot({**state, **snapshot_usage_for_summary(state)})


def _summarize_usage_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    by_model_raw: dict[str, _PerModel] = state.get("_usage") or {}
    by_model: dict[str, dict[str, Any]] = {}
    total_input = 0
    total_cached = 0
    total_output = 0
    total_reasoning = 0
    total_calls = 0
    total_cost: float | None = 0.0
    reconstructed_costs = _context_inspector_costs_by_model(state)

    for model, rec in by_model_raw.items():
        cost = _recorded_cost_usd(model, rec, reconstructed=reconstructed_costs)
        cache_pct = _cache_hit_pct(rec["cached_input_tokens"], rec["input_tokens"])
        by_model[model] = {
            "calls": rec["calls"],
            "input_tokens": rec["input_tokens"],
            "cached_input_tokens": rec["cached_input_tokens"],
            "output_tokens": rec["output_tokens"],
            "reasoning_tokens": rec["reasoning_tokens"],
            "cache_hit_pct": cache_pct,
            "estimated_cost_usd": cost,
        }
        total_input += rec["input_tokens"]
        total_cached += rec["cached_input_tokens"]
        total_output += rec["output_tokens"]
        total_reasoning += rec["reasoning_tokens"]
        total_calls += rec["calls"]
        if cost is None:
            total_cost = None
        elif total_cost is not None:
            total_cost += cost

    primary_model = ""
    if by_model_raw:
        ranked = sorted(
            by_model_raw.items(),
            key=lambda kv: (kv[1]["output_tokens"], kv[1]["calls"]),
            reverse=True,
        )
        primary_model = ranked[0][0]

    overall_cache_pct = _cache_hit_pct(total_cached, total_input)
    return {
        "by_model": by_model,
        "primary_model": primary_model,
        "totals": {
            "calls": total_calls,
            "input_tokens": total_input,
            "cached_input_tokens": total_cached,
            "output_tokens": total_output,
            "reasoning_tokens": total_reasoning,
            "total_tokens": total_input + total_output,
            "cache_hit_pct": overall_cache_pct,
            "estimated_cost_usd": total_cost,
        },
    }


def format_pr_footer(state: dict[str, Any]) -> str:
    """Render the 'Prepared by TARS …' line that goes at the end of every PR body.

    When ONE model contributed: name it in the headline.

    When MULTIPLE models contributed (typically a long-running session that
    survived a `TARS_AGENTIC_MODEL` env bump): list ALL of them in the headline
    sorted by output-token contribution descending. Never pick a single
    "primary" — that hides the model rotation and produces a footer that looks
    wrong to the user ("but I'm using a different model now…"). The per-model breakdown
    line follows whenever there is more than one model.
    """
    snapshot = summarize_usage(state)
    totals = snapshot["totals"]
    by_model = snapshot["by_model"]

    if not by_model or totals["total_tokens"] == 0:
        return "Prepared by TARS (no LLM activity recorded for this session)."

    models_by_output = sorted(
        by_model.items(),
        key=lambda kv: (kv[1]["output_tokens"], kv[1]["calls"]),
        reverse=True,
    )
    models_clause = ", ".join(f"`{m}`" for m, _ in models_by_output)
    line = (
        f"Prepared by TARS using {models_clause} — "
        f"{fmt_int(totals['total_tokens'])} tokens "
        f"({fmt_int(totals['input_tokens'])} in / {fmt_int(totals['output_tokens'])} out, "
        f"{totals['cache_hit_pct']:.1f}% cache hits), "
        f"est. cost {fmt_cost(totals['estimated_cost_usd'])}, "
        f"{totals['calls']} LLM calls."
    )
    if len(by_model) > 1:
        breakdown_parts = []
        for model, rec in models_by_output:
            cost = fmt_cost(rec["estimated_cost_usd"])
            breakdown_parts.append(
                f"`{model}`: {rec['calls']} calls, "
                f"{fmt_int(rec['input_tokens'] + rec['output_tokens'])} tokens, "
                f"{rec['cache_hit_pct']:.1f}% cached, {cost}"
            )
        line += "\nPer-model: " + " · ".join(breakdown_parts) + "."
    return line
