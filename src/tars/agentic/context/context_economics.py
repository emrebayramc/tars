"""Context economics helpers: naive-replay estimator and bounded carryover compaction."""

from __future__ import annotations

import logging
from typing import Any

_log = logging.getLogger(__name__)

_DEFAULT_CARRYOVER_TARGET_PCT = 0.12
_DEFAULT_KEEP_RECENT_SNAPSHOTS = 12


def _canonical_revision(state: dict[str, Any]) -> int:
    view = state.get("_objective_compatibility")
    if isinstance(view, dict):
        return view["revision"]
    try:
        return max(0, int(state.get("_canonical_state_revision") or 0))
    except (TypeError, ValueError):
        return 0


def filter_stale_correction_context(state: dict[str, Any], text: str) -> str:
    """Remove derived correction directives superseded by canonical state.

    Session summaries are asynchronous, derived caches. Once a canonical
    correction revision exists, their ``LATEST_USER_DIRECTIVES`` field can
    describe the correction that preceded it and must not be replayed as a
    live instruction. Embedded canonical blocks are also discarded because
    prompt assembly adds the authoritative current block separately.
    """
    if not text or _canonical_revision(state) == 0:
        return text

    filtered: list[str] = []
    in_embedded_canonical_block = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("<canonical_correction_state"):
            in_embedded_canonical_block = True
            continue
        if in_embedded_canonical_block:
            if stripped.lower() == "</canonical_correction_state>":
                in_embedded_canonical_block = False
            continue
        if stripped.upper().startswith("LATEST_USER_DIRECTIVES:"):
            continue
        filtered.append(line)
    return "\n".join(filtered).strip()


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        _log.warning("non-numeric token count %r counted as 0", value)
        return 0


def _record_tokens(record: Any, *, prefer_original_for_capsule: bool = False) -> int:
    if not isinstance(record, dict):
        return 0
    if prefer_original_for_capsule and record.get("compacted_turn_capsule") is True:
        original = max(0, _to_int(record.get("capsule_original_tokens")))
        if original > 0:
            return original
    return max(0, _to_int(record.get("approx_input_tokens")))


def _capsule_record(compacted: list[dict[str, Any]], *, target_tokens: int) -> dict[str, Any]:
    first_turn = next(
        (r.get("turn_id") for r in compacted if isinstance(r.get("turn_id"), int)),
        None,
    )
    last_turn = next(
        (r.get("turn_id") for r in reversed(compacted) if isinstance(r.get("turn_id"), int)),
        None,
    )
    compacted_tokens = sum(_record_tokens(r, prefer_original_for_capsule=True) for r in compacted)
    return {
        "compacted_turn_capsule": True,
        "capsule_entries": len(compacted),
        "capsule_first_turn_id": first_turn,
        "capsule_last_turn_id": last_turn,
        "capsule_original_tokens": compacted_tokens,
        "approx_input_tokens": target_tokens,
        "summary": (
            f"Compacted {len(compacted)} older prompt snapshots "
            f"(turns {first_turn}..{last_turn}) to bounded carryover."
        ),
    }


def compute_run_token_estimates(state: dict[str, Any]) -> dict[str, Any]:
    """Compute conservative run-level naive/actual token totals and efficiency."""
    snapshots = state.get("_prompt_snapshots")
    prompt_snapshots = snapshots if isinstance(snapshots, list) else []

    sum_inputs = sum(
        _record_tokens(rec, prefer_original_for_capsule=True)
        for rec in prompt_snapshots
    )
    has_naive_input_baseline = sum_inputs > 0

    inspector = state.get("_context_inspector")
    inspector_records = inspector if isinstance(inspector, list) else []
    sum_outputs = 0
    sum_actual_inputs = 0
    for rec in inspector_records:
        if not isinstance(rec, dict):
            continue
        sum_outputs += max(0, _to_int(rec.get("actual_output_tokens")))
        sum_actual_inputs += max(0, _to_int(rec.get("actual_input_tokens")))

    naive_total = max(0, sum_inputs + sum_outputs) if has_naive_input_baseline else 0
    actual_total = max(0, sum_actual_inputs + sum_outputs)
    efficiency_pct = None
    if naive_total > 0:
        efficiency_pct = round(100.0 * (naive_total - actual_total) / naive_total, 2)

    return {
        "naive_total": naive_total,
        "actual_total": actual_total,
        "efficiency_pct": efficiency_pct,
    }


def compact_into_turn_caps(
    state: dict[str, Any],
    *,
    carryover_tokens_target_percent: float = _DEFAULT_CARRYOVER_TARGET_PCT,
    keep_recent_snapshots: int = _DEFAULT_KEEP_RECENT_SNAPSHOTS,
) -> dict[str, Any]:
    """Compact older prompt snapshots into one bounded carryover capsule.

    The compaction mutates only `state['_prompt_snapshots']` and only for old,
    non-recent snapshots. Recent snapshots remain verbatim.
    """
    records = state.get("_prompt_snapshots")
    if not isinstance(records, list):
        return {"action": "noop", "reason": "no_snapshots"}

    keep_recent = max(1, int(keep_recent_snapshots))
    snapshots_before = len(records)
    if snapshots_before <= keep_recent:
        return {
            "action": "noop",
            "reason": "below_keep_recent_threshold",
            "snapshots_before": snapshots_before,
        }

    older = [r for r in records[:-keep_recent] if isinstance(r, dict)]
    recent = [r for r in records[-keep_recent:] if isinstance(r, dict)]
    if not older:
        return {
            "action": "noop",
            "reason": "no_older_snapshots",
            "snapshots_before": snapshots_before,
        }

    reference_tokens = max(1, _record_tokens(recent[-1]) if recent else 1)
    pct = max(0.01, float(carryover_tokens_target_percent))
    target_tokens = max(1, int(reference_tokens * pct))

    older_tokens = [_record_tokens(r) for r in older]
    old_tokens_before = sum(older_tokens)
    if old_tokens_before <= target_tokens:
        return {
            "action": "noop",
            "reason": "already_within_target",
            "snapshots_before": snapshots_before,
            "old_tokens_before": old_tokens_before,
            "target_tokens": target_tokens,
        }

    running = old_tokens_before
    compact_count = 0
    for token_count in older_tokens:
        if running <= target_tokens:
            break
        running -= token_count
        compact_count += 1

    compact_count = min(max(1, compact_count), len(older))
    compacted = older[:compact_count]
    kept_older = older[compact_count:]
    capsule = _capsule_record(compacted, target_tokens=target_tokens)

    state["_prompt_snapshots"] = [capsule, *kept_older, *recent]

    telemetry = state.get("_context_economics")
    if not isinstance(telemetry, dict):
        telemetry = {}
    telemetry["auto_compact_runs"] = max(0, _to_int(telemetry.get("auto_compact_runs"))) + 1
    telemetry["auto_compact_compacted_snapshots"] = (
        max(0, _to_int(telemetry.get("auto_compact_compacted_snapshots"))) + compact_count
    )
    telemetry["carryover_target_pct"] = pct
    telemetry["last_compaction"] = {
        "action": "compacted",
        "snapshots_before": snapshots_before,
        "snapshots_after": len(state["_prompt_snapshots"]),
        "compacted_count": compact_count,
        "old_tokens_before": old_tokens_before,
        "old_tokens_after": running,
        "target_tokens": target_tokens,
    }
    state["_context_economics"] = telemetry

    return telemetry["last_compaction"]
