"""Evidence-qualified exploration receipts."""

from __future__ import annotations

import json
from typing import Any


class ExplorationResult(str):
    """A terminal source finding or incomplete receipt; never an implicit continuation."""

    def __new__(
        cls, summary: str, *, status: str, reason: str, iterations: int,
        transcript: list[dict[str, Any]], task_id: str,
        error: dict[str, Any] | None = None,
    ):
        payload = {
            "status": status, "qualification": "source_only" if status == "qualified" else "none",
            "reason": reason, "iterations": iterations, "task_id": task_id,
            "summary": summary, "evidence": transcript[1:], "resumable": False,
        }
        if error is not None:
            payload["error"] = error
        result = super().__new__(cls, json.dumps(payload, ensure_ascii=False))
        result.status = status
        result.iterations = iterations
        return result
