"""Keep repeated historical receipts compact without discarding their contents."""
from __future__ import annotations

import json
from hashlib import sha256
from typing import Any


def pending_remote_call_ids(state: dict[str, Any]) -> set[str]:
    return {
        call["call_id"]
        for batch in state.get("_tool_calls_pending") or []
        if isinstance(batch, list)
        for call in batch
        if isinstance(call, dict) and isinstance(call.get("call_id"), str)
    }


def _digest(value: Any) -> bytes:
    return sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).digest()


def compact_historical_observations(state: dict[str, Any]) -> None:
    observations = state.get("_objective_result_observations")
    if not isinstance(observations, list):
        return
    compacted: list[Any] = []
    groups: dict[bytes, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    results: dict[str, list[dict[str, Any]]] = {}
    for observation in observations:
        if (not isinstance(observation, dict) or "observed_at" not in observation
                or not isinstance(observation.get("_reobserved_at", []), list)):
            compacted.append(observation)
            continue
        identity = {
            key: value for key, value in observation.items()
            if key not in {"observed_at", "_reobserved_at"}
        }
        group = groups.setdefault(_digest(identity), [])
        prior = next((entry for candidate, entry in group if candidate == identity), None)
        if prior is None:
            prior = dict(observation)
            if "_reobserved_at" in prior:
                prior["_reobserved_at"] = list(prior["_reobserved_at"])
            group.append((identity, prior))
            compacted.append(prior)
            result = observation.get("result")
            if isinstance(result, dict) and isinstance(result.get("tool_call_id"), str):
                results.setdefault(result["tool_call_id"], []).append(result)
        else:
            prior.setdefault("_reobserved_at", []).append(observation["observed_at"])
            prior["_reobserved_at"].extend(observation.get("_reobserved_at") or [])
    state["_objective_result_observations"] = compacted

    inbox = state.get("_tool_result_inbox")
    if (state.get("_turn_in_flight") or not isinstance(inbox, dict)
            or not isinstance(inbox.get("by_call_id"), dict)):
        return
    pending = pending_remote_call_ids(state)
    remaining = {
        call_id: result for call_id, result in inbox["by_call_id"].items()
        if call_id in pending or not any(result == saved for saved in results.get(call_id, ()))
    }
    if remaining:
        inbox["by_call_id"] = remaining
    else:
        inbox.pop("by_call_id", None)
