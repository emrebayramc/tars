"""Change-tracked objective and checklist snapshots for both IDE streams."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_compatibility import compatibility_snapshot


class TaskPanelSnapshot:
    def __init__(self) -> None:
        self.previous: str | None = None

    def event(self, state: dict) -> dict[str, str] | None:
        snapshot = compatibility_snapshot(state, current_only=True)
        tasks = snapshot.pop("task_list")
        payload = json.dumps({**snapshot, "tasks": tasks})
        if payload == self.previous:
            return None
        self.previous = payload
        return {"event": "taskUpdate", "data": payload}
