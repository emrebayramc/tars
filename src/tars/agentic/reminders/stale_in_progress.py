"""Reminder: a single in_progress todo that has been in_progress for too many turns.

State:
- `state["_task_list"]` keys hold task records.
- `state["_in_progress_streak"]` (maintained here) is `{tid: turn_count}` —
  bumped each turn the same task is still in_progress, reset when it leaves
  in_progress or a different task takes that slot.

Fires after the same task has been in_progress for `_STREAK_THRESHOLD` turns
without completing — usually means the agent is stuck or drifted.
"""

from __future__ import annotations

from typing import Any

from tars.agentic.objective.objective_compatibility import task_view, tree_enabled

_STREAK_THRESHOLD = 4


def provide(state: dict[str, Any], _history: list[dict[str, Any]] | None) -> str | None:
    task_list = task_view(state) or {}
    if not task_list:
        return None
    in_progress = [t for t in task_list.values() if t.get("status") == "in_progress"]
    streaks: dict[str, int] = state.get("_in_progress_streak") or {}
    in_progress_ids = {t["id"] for t in in_progress}
    streaks = {tid: count for tid, count in streaks.items() if tid in in_progress_ids}
    for task in in_progress:
        tid = task["id"]
        streaks[tid] = streaks.get(tid, 0) + 1
    state["_in_progress_streak"] = streaks
    stuck = [
        (tid, streaks[tid]) for tid in streaks if streaks[tid] >= _STREAK_THRESHOLD
    ]
    if not stuck:
        return None
    tid, n = stuck[0]
    desc = task_list.get(tid, {}).get("description", tid)
    if tree_enabled(state):
        return (
            f"Work {desc!r} has remained active for {n} turns. Resume it or report a concrete "
            "blocker; tree changes require UpdateObjectiveTree at the committed revision."
        )
    return (
        f"Todo {desc!r} has been in_progress for {n} turns without completion. "
        "Either finish it now, split it, or mark it cancelled with a reason."
    )
