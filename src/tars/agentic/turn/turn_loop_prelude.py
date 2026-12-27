from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any


def log_turn_start(
    state: dict[str, Any], user_text: str, cwd: str, sid: str, log: logging.Logger,
) -> None:
    log.info("turn START sid=%s cwd=%s preview=%r", sid, cwd, user_text[:120].replace("\n", " "))
    state["_current_user_text"] = user_text


def prepare_turn_start_state(
    *,
    state: dict[str, Any],
    user_text: str,
    sync_complex_plan_gate: Any,
    seed_objective_for_turn: Any,
    reset_task_list_for_new_objective: Any,
    log: logging.Logger,
) -> None:
    state["_current_user_text"] = user_text
    if not state.get("_restart_resume_mode"):
        state["_turn_viewed_images"] = {}
    from tars.agentic.primary.primary_turn_scope import primary_posture, primary_scope_for_state
    from tars.agentic.pull_requests.pr_work_scope import restore_pr_work_scope

    primary_posture(state)
    restore_pr_work_scope(state)

    from tars.agentic.objective.objective_admission import require_objective_control
    from tars.agentic.objective.objective_storage import storage_for_state

    if storage_for_state(state) is not None:
        require_objective_control(state)
    elif primary_scope_for_state(state):
        state["main_objective"] = user_text
        state["current_objective"] = user_text
    else:
        previous_objective, seed_objective = seed_objective_for_turn(state, user_text)
        reset_task_list_for_new_objective(
            state,
            user_text=user_text,
            previous_objective=previous_objective,
            seed_objective=seed_objective,
            has_pending_resume=isinstance(state.get("pending_tool"), dict),
        )
    sync_complex_plan_gate(state, user_text)


def note_finished_tasks(state: dict[str, Any]) -> None:
    """Remember a checklist that was already finished when this message arrived."""
    tasks = state.get("_task_list") or {}
    finished = all(
        task.get("status") in {"completed", "cancelled", "superseded"} for task in tasks.values()
    )
    state["_finished_task_list"] = deepcopy(tasks) if finished else {}


def reset_stale_in_progress_tasks(state: dict[str, Any], log: logging.Logger) -> None:
    from tars.agentic.objective.objective_compatibility import tree_enabled

    if tree_enabled(state):
        return
    task_list: dict[str, Any] = state.get("_task_list") or {}
    stale = [task for task in task_list.values() if task.get("status") == "in_progress"]
    if not stale:
        return
    for task in stale:
        task["status"] = "pending"
    state["_task_list"] = task_list
    state["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    log.info("turn start: reset %d stale in_progress tasks to pending", len(stale))
