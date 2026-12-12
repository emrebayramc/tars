from __future__ import annotations

from typing import Any

from tars.runtime_context import turn_scratch


def select_replay_kept_call_ids(
    state: dict[str, Any],
    chain: list[dict[str, Any]],
    *,
    requested_ids: list[str],
    manual_pinned_ids: list[str],
    auto_pinned_ids: list[str],
) -> set[str]:
    import tars.agentic.evidence.action_log as _action_log
    valid_entries = [entry for entry in chain if entry.get("call_id")]
    if not valid_entries:
        return set()


    budget = max(
        0,
        int(
            _action_log._FUNCTION_REPLAY_INLINE_BYTES_BUDGET
        ),
    )
    for key in ("_stream_timeout_replay_budget", "_context_pressure_replay_budget"):
        value = state.get(key)
        if isinstance(value, int) and value > 0:
            budget = min(budget, value)

    def _inline_cost(entry: dict[str, Any]) -> int:
        return len(str(entry.get("output") or "")) + len(
            str(entry.get("arguments_json") or "")
        )

    by_call_id = {str(entry["call_id"]): entry for entry in valid_entries}
    explicit_ids = requested_ids + manual_pinned_ids
    demoted: set[str] = turn_scratch(state).setdefault("_replay_demoted_call_ids", set())
    if not isinstance(demoted, set):
        demoted = set(demoted)
        turn_scratch(state)["_replay_demoted_call_ids"] = demoted
    if state.get("_replay_probe"):
        demoted = set(demoted)

    kept = {call_id for call_id in explicit_ids if call_id in by_call_id}
    newest_call_id = str(valid_entries[-1]["call_id"])
    kept.add(newest_call_id)
    demoted -= kept
    used = sum(_inline_cost(by_call_id[call_id]) for call_id in kept)

    for call_id in reversed(auto_pinned_ids):
        entry = by_call_id.get(call_id)
        if entry is None or call_id in kept or call_id in demoted:
            continue
        cost = _inline_cost(entry)
        if used + cost > budget:
            continue
        kept.add(call_id)
        used += cost

    for entry in reversed(valid_entries):
        call_id = str(entry["call_id"])
        if call_id in kept or call_id in demoted:
            continue
        cost = _inline_cost(entry)
        if used + cost > budget:
            break
        kept.add(call_id)
        used += cost

    demoted.update(
        str(entry["call_id"]) for entry in valid_entries if str(entry["call_id"]) not in kept
    )
    return kept
