"""Bound model-facing exploration receipts without discarding exact evidence."""

from __future__ import annotations

import json
from typing import Any


def project_exploration_receipt(exploration: dict[str, Any]) -> dict[str, Any]:
    evidence = exploration.get("evidence")
    exchanges = evidence if isinstance(evidence, list) else []
    count = len(exchanges) // 2
    latest = []
    for exchange in range(max(1, count - 7), count + 1):
        call, result = exchanges[exchange * 2 - 2 : exchange * 2]
        latest.append({
            "exchange": exchange,
            "tool": call.get("name"),
            "arguments_preview": str(call.get("arguments", ""))[:160],
            "output_chars": len(str(result.get("output", ""))),
        })
    return {
        **{key: value for key, value in exploration.items() if key != "evidence"},
        "evidence_exchanges": count,
        "latest_evidence_index": latest,
        "evidence_retrieval": (
            "Use AwaitShell with task_id and action.kind=inspect, exchange (1-based), "
            "field (output or arguments), start, and length to retrieve "
            "exact retained evidence."
        ),
    }


def exploration_evidence(
    exploration: dict[str, Any], *, exchange: int, field: str = "output",
    start: int = 0, length: int = 12000,
) -> str:
    evidence = exploration.get("evidence")
    if not isinstance(evidence, list):
        return "ERROR: Exploration evidence unavailable."
    if (
        type(exchange) is not int or not 1 <= exchange <= len(evidence) // 2
        or type(field) is not str or field not in {"output", "arguments"}
        or type(start) is not int or start < 0
        or type(length) is not int or not 1 <= length <= 12000
    ):
        return "ERROR: Invalid evidence exchange or character range."
    call, result = evidence[exchange * 2 - 2 : exchange * 2]
    text = str(result.get("output", "")) if field == "output" else str(call.get("arguments", ""))
    return json.dumps(
        {
            "exchange": exchange, "name": call["name"], "field": field,
            "total_chars": len(text), "start": start, field: text[start : start + length],
        },
        ensure_ascii=False,
    )


def exploration_evidence_receipt(
    task_id: str, serialized: str, *, exchange: int, field: str = "output",
    start: int = 0, length: int = 12000,
) -> dict[str, Any]:
    exploration = json.loads(serialized)
    if not isinstance(exploration, dict) or exploration.get("task_id") != task_id:
        return {"ok": False, "error": "Exploration evidence belongs to a different task."}
    exact = exploration_evidence(
        exploration, exchange=exchange, field=field, start=start, length=length,
    )
    if exact.startswith("ERROR:"):
        return {"ok": False, "error": exact}
    return {"ok": True, "task_id": task_id, "evidence": json.loads(exact)}
