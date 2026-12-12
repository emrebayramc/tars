"""Atomic updates and snapshots of shared session usage."""
from __future__ import annotations

import threading
from copy import deepcopy
from typing import Any

USAGE_LOCK = threading.RLock()
USAGE_STATE_KEYS = frozenset({
    "_usage", "_usage_calls", "_agent_usage", "_classifier_usage",
    "_usage_version", "_usage_pr_checkpoint", "_pending_pr_usage_checkpoint",
})


def _snapshot_usage(state: dict[str, Any]) -> dict[str, Any]:
    with USAGE_LOCK:
        return {
            key: list(state[key]) if key == "_usage_calls" and isinstance(state[key], list)
            else deepcopy(state[key])
            for key in USAGE_STATE_KEYS if key in state
        }


def snapshot_usage_state(state: dict[str, Any]) -> dict[str, Any]:
    snapshot = _snapshot_usage(state)
    if "_usage_calls" in snapshot:
        snapshot["_usage_calls"] = deepcopy(snapshot["_usage_calls"])
    return snapshot


def snapshot_usage_for_summary(state: dict[str, Any]) -> dict[str, Any]:
    """Ledger entries are immutable after publication; summaries only read them."""
    return _snapshot_usage(state)


def category_usage_records(
    state: dict[str, Any], key: str, category: str,
) -> dict[str, Any]:
    """Project exact per-call costs when the category ledger is complete."""
    records = deepcopy(state.get(key) or {})
    calls = state.get("_usage_calls") or state.get("usage_calls") or []
    for model, rec in records.items():
        matching = [
            call for call in calls if isinstance(call, dict)
            and call.get("model") == model and call.get("category") == category
        ]
        if len(matching) != rec.get("calls") or not matching:
            covered = int(rec.get("costed_calls") or 0) + int(rec.get("uncosted_calls") or 0)
            rec["uncosted_calls"] = int(rec.get("uncosted_calls") or 0) + max(
                0, int(rec.get("calls") or 0) - covered,
            )
            continue
        from tars.usage_summary import recorded_call_cost

        costs = [recorded_call_cost(call) for call in matching]
        rec["costed_calls"] = sum(cost is not None for cost in costs)
        rec["uncosted_calls"] = len(costs) - rec["costed_calls"]
        rec["estimated_cost_usd"] = sum(cost for cost in costs if cost is not None)
    return records
