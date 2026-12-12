"""Request-shape attribution is a proxy, not provider-side context accounting."""
from __future__ import annotations

from typing import Any

from tars.agentic.usage._usage import estimate_cost_usd


def _prorate_tokens_by_bucket(buckets: dict[str, int], total_tokens: int) -> dict[str, int]:
    if total_tokens <= 0:
        return {label: 0 for label in buckets}
    total_chars = sum(max(0, chars) for chars in buckets.values())
    if total_chars <= 0:
        return {label: 0 for label in buckets}
    weighted = [
        (label, total_tokens * max(0, chars) / total_chars) for label, chars in buckets.items()
    ]
    allocation = {label: int(value) for label, value in weighted}
    remainder = total_tokens - sum(allocation.values())
    ranked = sorted(weighted, key=lambda item: (item[1] - int(item[1]), item[1]), reverse=True)
    for label, _ in ranked[:remainder]:
        allocation[label] += 1
    return allocation


def _prorate_cost_by_bucket(
    buckets: dict[str, int], total_cost_usd: float | None,
) -> dict[str, float] | None:
    if total_cost_usd is None:
        return None
    total_chars = sum(max(0, chars) for chars in buckets.values())
    if total_chars <= 0:
        return {label: 0.0 for label in buckets}
    return {label: total_cost_usd * max(0, chars) / total_chars for label, chars in buckets.items()}


def usage_attribution(
    record: dict[str, Any], *, model: str, input_tokens: int,
    cached_input_tokens: int, output_tokens: int,
) -> dict[str, Any]:
    buckets = record.get("buckets") or {}
    chain = record.get("chain") or {}
    # The wire request omits retained provider history. Its character shares cannot
    # allocate the provider's billed input, even when that input is mostly cached.
    available = not chain.get("chained") and bool(sum(buckets.values()))
    inputs = _prorate_tokens_by_bucket(buckets, input_tokens) if available else {}
    uncached = (_prorate_tokens_by_bucket(buckets, max(0, input_tokens - cached_input_tokens))
                if available else {})
    input_cost = estimate_cost_usd(model, input_tokens=input_tokens,
                                   cached_input_tokens=cached_input_tokens, output_tokens=0)
    return {
        "bucket_attribution_basis": "request_chars_proxy" if available else "unavailable",
        "bucket_input_tokens_prorated": inputs,
        "bucket_uncached_input_tokens_prorated": uncached,
        "bucket_output_tokens_prorated": {},
        "bucket_estimated_cost_usd_prorated": (
            _prorate_cost_by_bucket(buckets, input_cost) if available else None
        ),
        "bucket_input_tokens_estimate": inputs,
        "bucket_uncached_input_tokens_estimate": uncached,
        "unattributed_input_tokens": 0 if available else input_tokens,
        "unattributed_output_tokens": output_tokens,
    }
