"""Reminder: pending todos with nothing in progress.

Fires when `state["_task_list"]` has at least one `pending` item AND zero
`in_progress` items. The agent might have set up a checklist and then drifted
off — this nudges it back.
"""

from __future__ import annotations

from typing import Any

from tars.agentic.objective.objective_compatibility import task_view, tree_enabled


def provide(state: dict[str, Any], _history: list[dict[str, Any]] | None) -> str | None:
    task_list = task_view(state) or {}
    if not task_list:
        return None
    pending = [t for t in task_list.values() if t.get("status") == "pending"]
    in_progress = [t for t in task_list.values() if t.get("status") == "in_progress"]
    if not pending or in_progress:
        return None
    first = pending[0].get("description", "(no description)")
    n = len(pending)
    if tree_enabled(state):
        return (
            f"You have {n} pending tree node(s) and nothing active. "
            f"Use UpdateObjectiveTree at the committed revision to select work (next: {first!r}). "
            "Do not present a continue/what-next option menu."
        )
    return (
        f"You have {n} pending todo(s) and nothing in_progress. "
        f"Pick one (next: {first!r}), call TodoWrite to mark it in_progress, then act. "
        "Do not present a continue/what-next option menu."
    )
