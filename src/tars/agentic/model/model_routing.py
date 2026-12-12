from __future__ import annotations

import os
from typing import Any

from tars.agentic.model.model_catalog import default_model
from tars.agentic.model.session_model import session_model_for_state
from tars.agentic.objective.objective_compatibility import task_view
from tars.approved_plan import approved_plan_text

_TASK_COMPLETED_STATUSES = frozenset({"completed", "cancelled"})


def _model_strong() -> str:
    return (
        os.environ.get("TARS_STRONG_MODEL")
        or (
            os.environ.get("TARS_AGENTIC_MODEL")
            if os.environ.get("TARS_USE_AGENTIC_MODEL_AS_STRONG_FALLBACK") == "1"
            else None
        )
        or default_model()
    )


def _model_heavy() -> str:
    return (
        os.environ.get("TARS_ESCALATION_MODEL")
        or os.environ.get("TARS_AGENTIC_MODEL")
        or os.environ.get("TARS_ORCHESTRATOR_MODEL")
        or default_model()
    )


def _model_coding() -> str:
    return os.environ.get("TARS_CODING_MODEL") or default_model()


def _model_light() -> str:
    return (
        os.environ.get("TARS_LIGHT_MODEL")
        or os.environ.get("TARS_EXPLORE_MODEL")
        or os.environ.get("TARS_STRONG_MODEL")
        or (
            os.environ.get("TARS_ORCHESTRATOR_MODEL")
            if os.environ.get("TARS_USE_ORCHESTRATOR_MODEL_AS_LIGHT_FALLBACK") == "1"
            else None
        )
        or (
            os.environ.get("TARS_AGENTIC_MODEL")
            if os.environ.get("TARS_USE_AGENTIC_MODEL_AS_LIGHT_FALLBACK") == "1"
            else None
        )
        or default_model()
    )


def _has_active_work_context(state: dict[str, Any] | None) -> bool:
    if not state:
        return False
    if approved_plan_text(state):
        return True
    task_list = task_view(state) or {}
    if isinstance(task_list, dict):
        for task in task_list.values():
            if not isinstance(task, dict):
                continue
            status = str(task.get("status") or "").strip().lower()
            if status and status not in _TASK_COMPLETED_STATUSES:
                return True
    summary = state.get("_session_summary")
    if isinstance(summary, str):
        for line in summary.splitlines():
            if not line.strip().upper().startswith("CURRENT_TASK:"):
                continue
            task = line.split(":", 1)[1].strip().lower() if ":" in line else ""
            if task and task not in {"none", "none yet", "n/a"}:
                return True
    return False


def _classify_task_model(user_text: str, state: dict[str, Any] | None = None) -> str:
    del user_text
    pinned_model = session_model_for_state(state)
    if pinned_model:
        return pinned_model
    return _model_coding()
