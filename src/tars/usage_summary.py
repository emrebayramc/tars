"""Recorded-cost helpers for persisted usage records."""

from __future__ import annotations

import math
from typing import Any


def _safe_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def recorded_cost_value(value: Any) -> float | None:
    """Validate recorded dollars without turning missing/invalid values into zero."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def recorded_call_cost(record: dict[str, Any]) -> float | None:
    if "estimated_cost_usd" in record:
        return recorded_cost_value(record["estimated_cost_usd"])
    tariff = record.get("tariff")
    rates = tariff.get("rates") if isinstance(tariff, dict) else None
    if not isinstance(rates, dict):
        return None
    required = ("input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost")
    prices = {key: recorded_cost_value(rates.get(key)) for key in required}
    if any(value is None for value in prices.values()):
        return None
    input_tokens = _safe_non_negative_int(record.get("input_tokens"))
    cached = min(input_tokens, _safe_non_negative_int(record.get("cached_input_tokens")))
    input_multiplier = output_multiplier = 1.0
    threshold = _safe_non_negative_int(rates.get("long_context_threshold"))
    if threshold and input_tokens > threshold:
        input_multiplier = recorded_cost_value(rates.get("long_context_input_multiplier", 1))
        output_multiplier = recorded_cost_value(rates.get("long_context_output_multiplier", 1))
        if input_multiplier is None or output_multiplier is None:
            return None
    return recorded_cost_value(
        (
            (input_tokens - cached) * prices["input_cost_per_token"]
            + cached * prices["cache_read_input_token_cost"]
        )
        * input_multiplier
        + _safe_non_negative_int(record.get("output_tokens"))
        * prices["output_cost_per_token"]
        * output_multiplier
    )
