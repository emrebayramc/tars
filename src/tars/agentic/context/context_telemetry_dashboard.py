"""Aggregated context-economics dashboard payloads.

This module computes compact, UI-facing summaries from context-inspector records
without changing the canonical per-record telemetry format.
"""

from __future__ import annotations

from typing import Any

from tars.agentic.context.context_economics import compute_run_token_estimates


def _safe_int(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _usage_cache_totals(usage: Any) -> dict[str, int | float | None]:
    records = usage if isinstance(usage, dict) else {}
    valid_records = [record for record in records.values() if isinstance(record, dict)]
    calls = sum(_safe_int(record.get("calls")) for record in valid_records)
    input_tokens = sum(_safe_int(record.get("input_tokens")) for record in valid_records)
    cached_input_tokens = sum(
        _safe_int(record.get("cached_input_tokens")) for record in valid_records
    )
    return {
        "calls": calls,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "cache_hit_pct": (
            None if input_tokens == 0 else round(100.0 * cached_input_tokens / input_tokens, 2)
        ),
    }


def context_economics_dashboard_payload(state: dict[str, Any]) -> dict[str, Any]:
    records = state.get("_context_inspector")
    recs = records if isinstance(records, list) else []

    totals = {
        "records": len(recs),
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "uncached_input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0.0,
    }
    bucket_uncached_totals: dict[str, int] = {}

    for rec in recs:
        if not isinstance(rec, dict):
            continue
        totals["input_tokens"] += _safe_int(rec.get("input_tokens"))
        totals["cached_input_tokens"] += _safe_int(rec.get("cached_input_tokens"))
        totals["uncached_input_tokens"] += _safe_int(rec.get("uncached_input_tokens"))
        totals["output_tokens"] += _safe_int(rec.get("output_tokens"))

        cost = rec.get("estimated_cost_usd")
        if isinstance(cost, (int, float)):
            totals["estimated_cost_usd"] += float(cost)

        bucket_uncached = rec.get("bucket_uncached_input_tokens_prorated")
        if isinstance(bucket_uncached, dict):
            for label, value in bucket_uncached.items():
                label_text = str(label)
                prior = bucket_uncached_totals.get(label_text, 0)
                bucket_uncached_totals[label_text] = prior + _safe_int(value)

    cache_hit_pct = None
    if totals["input_tokens"] > 0:
        cache_hit_pct = round(100.0 * totals["cached_input_tokens"] / totals["input_tokens"], 2)

    run_est = compute_run_token_estimates(state)

    economics_state = state.get("_context_economics")
    if not isinstance(economics_state, dict):
        economics_state = {}

    top_uncached_buckets = [
        {"bucket": label, "uncached_input_tokens": value}
        for label, value in sorted(
            bucket_uncached_totals.items(),
            key=lambda item: item[1],
            reverse=True,
        )[:5]
    ]

    latest = recs[-1] if recs and isinstance(recs[-1], dict) else {}
    latest_record = {
        "turn_id": latest.get("turn_id"),
        "iteration": latest.get("iteration"),
        "attempt": latest.get("attempt"),
        "model": latest.get("model"),
        "cache_hit_pct": latest.get("cache_hit_pct"),
        "run_efficiency_pct": latest.get("run_efficiency_pct"),
    }

    return {
        "totals": {
            **totals,
            "estimated_cost_usd": round(totals["estimated_cost_usd"], 6),
            "cache_hit_pct": cache_hit_pct,
        },
        "run": {
            "naive_total_tokens": _safe_int(run_est.get("naive_total")),
            "actual_total_tokens": _safe_int(run_est.get("actual_total")),
            "efficiency_pct": run_est.get("efficiency_pct"),
        },
        "compaction": {
            "auto_compact_runs": _safe_int(economics_state.get("auto_compact_runs")),
            "auto_compact_compacted_snapshots": _safe_int(
                economics_state.get("auto_compact_compacted_snapshots")
            ),
            "carryover_target_pct": economics_state.get("carryover_target_pct"),
            "last_compaction": economics_state.get("last_compaction"),
        },
        "top_uncached_buckets": top_uncached_buckets,
        "latest_record": latest_record,
        "classifier_usage": _usage_cache_totals(state.get("_classifier_usage")),
        "agent_usage": _usage_cache_totals(state.get("_agent_usage")),
    }
