from __future__ import annotations

from typing import Any

from tars.agentic.objective.objective_compatibility import task_view
from tars.agentic.pull_requests.delivery_boundary import delivery_boundary_mutation_block
from tars.agentic.tools.tool_mutation import (
    tool_can_mutate as _tool_can_mutate,
)
from tars.agentic.usage.execution_budget_guidance import (
    format_execution_budget_instruction,
    note_execution_budget_iteration,
)
from tars.approved_plan import approved_plan_text
from tars.runtime_context import turn_scratch

__all__ = ["format_execution_budget_instruction", "note_execution_budget_iteration"]

_TASK_SIZES = frozenset({"small", "standard", "complex"})

_LEGACY_EXECUTION_BUDGET_QUESTION_IDS = frozenset({"tars_execution_budget_planned_handoff"})

def _normalized_task_size(task_size: Any) -> str:
    value = str(task_size or "").strip().lower()
    return value if value in _TASK_SIZES else "standard"


def turn_iterations_used(budget: dict[str, Any]) -> int:
    return max(0, int(budget.get("turn_iterations_used", budget.get("iterations_used")) or 0))


def _has_task_plan(state: dict[str, Any], budget: dict[str, Any]) -> bool:
    if approved_plan_text(state):
        return True
    task_list = task_view(state)
    return bool(budget.get("plan_established") and isinstance(task_list, dict) and task_list)


def is_legacy_execution_budget_question(question: Any) -> bool:
    return (
        isinstance(question, dict)
        and str(question.get("id") or "") in _LEGACY_EXECUTION_BUDGET_QUESTION_IDS
    )


def filter_legacy_execution_budget_questions(questions: Any) -> list[Any]:
    if not isinstance(questions, list):
        return []
    return [
        question
        for question in questions
        if not is_legacy_execution_budget_question(question)
    ]


def _drop_legacy_execution_budget_questions(state: dict[str, Any]) -> None:
    """Remove pending questions left behind by the retired budget handoff."""
    questions = state.get("_pending_questions")
    if isinstance(questions, list):
        kept = filter_legacy_execution_budget_questions(questions)
        if kept:
            state["_pending_questions"] = kept
        else:
            state.pop("_pending_questions", None)
            state.pop("_pending_questions_preamble", None)

    answer = state.get("_last_question_answer")
    if (
        isinstance(answer, dict)
        and str(answer.get("question_id") or "") in _LEGACY_EXECUTION_BUDGET_QUESTION_IDS
    ):
        state.pop("_last_question_answer", None)


def sync_execution_budget(state: dict[str, Any], routing: Any) -> dict[str, Any]:
    """Initialize a task budget or preserve it for a classified continuation."""
    existing = state.get("_execution_budget")
    current_turn_id = state.get("_current_turn_id")
    continuation = getattr(routing, "objective_update", "replace") == "preserve_main"
    continuation = continuation or isinstance(state.get("pending_tool"), dict) or bool(
        state.get("_inherited_question_pause_chain")
    )
    _drop_legacy_execution_budget_questions(state)
    same_turn = (
        isinstance(existing, dict)
        and isinstance(current_turn_id, int)
        and existing.get("objective_turn_id") == current_turn_id
    )

    if isinstance(existing, dict) and (continuation or same_turn):
        budget = existing
        task_size = _normalized_task_size(budget.get("task_size"))
        budget["task_size"] = task_size
        budget["iterations_used"] = max(0, int(budget.get("iterations_used") or 0))
        budget.pop("fresh_turn_budget_count", None)
        budget.pop("planned_handoff_emitted", None)
    else:
        task_size = _normalized_task_size(getattr(routing, "task_size", "standard"))
        budget = {
            "task_size": task_size,
            "iterations_used": 0,
            "objective_turn_id": current_turn_id if isinstance(current_turn_id, int) else None,
            "plan_established": False,
        }
        state["_execution_budget"] = budget

    if budget.get("turn_id") != current_turn_id:
        budget["turn_id"] = current_turn_id
        budget["turn_iterations_used"] = 0
    mode = str(state.get("_mode") or getattr(routing, "chat_mode", "execute")).strip().lower()
    budget["plan_required"] = mode in {"execute", "video"} and budget["task_size"] != "small"
    if not budget.get("plan_established") and continuation:
        task_list = task_view(state)
        budget["plan_established"] = isinstance(task_list, dict) and bool(task_list)
    if approved_plan_text(state):
        budget["plan_established"] = True
    if continuation and budget.get("plan_established"):
        turn_scratch(state)["_execution_plan_turn_id"] = current_turn_id
    return budget


def record_execution_plan(state: dict[str, Any]) -> None:
    turn_scratch(state)["_execution_plan_turn_id"] = state.get("_current_turn_id")
    budget = state.get("_execution_budget")
    if not isinstance(budget, dict):
        return
    task_list = task_view(state)
    budget["plan_established"] = isinstance(task_list, dict) and bool(task_list)


def plan_before_mutation_block(
    state: dict[str, Any] | None,
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> str | None:
    """Block mutation until a standard/complex execution task has a durable plan."""
    if not state or not _tool_can_mutate(tool_name, args):
        return None
    delivery_block = delivery_boundary_mutation_block(state, tool_name, args)
    if delivery_block:
        return delivery_block
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if primary_scope_for_state(state):
        # User/policy authority is checked at dispatch; an empty planning declaration
        # must not become a second approval gate.
        return None
    # A persisted batch reaches this path only after an explicit tool approval.
    # It is existing work, so it does not need a second new-work TodoWrite plan.
    # Keep this after the delivery boundary so approved work cannot bypass delivery checks.
    if state.get("_executing_approved_pending_batch"):
        return None
    budget = state.get("_execution_budget")
    if not isinstance(budget, dict) or not budget.get("plan_required"):
        return None
    if _has_task_plan(state, budget):
        return None
    return (
        "BLOCKED: Establish a concise TodoWrite plan before using mutating tools for this "
        "standard or complex task. A bounded read/search batch is allowed first so the plan "
        "can be evidence-based. This gate requires a plan, not separate user approval."
    )
