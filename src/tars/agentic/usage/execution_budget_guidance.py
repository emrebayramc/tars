"""Planning and post-delivery guidance with iteration telemetry."""
from __future__ import annotations

from typing import Any

from tars.runtime_context import turn_scratch


def format_execution_budget_instruction(state: dict[str, Any]) -> str:
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if primary_scope_for_state(state):
        return ""
    budget = state.get("_execution_budget")
    if not isinstance(budget, dict):
        return ""
    if budget.get("plan_required") and not budget.get("plan_established"):
        planning = (
            "Before mutation, establish a concise TodoWrite plan after only the bounded "
            "read/search needed to make it evidence-based.\n"
        )
    else:
        planning = ""
    boundary = turn_scratch(state).get("_delivery_boundary")
    post_delivery_checkpoint = (
        "A commit/push/PR delivery boundary was reached in this turn. Finish bounded "
        "read-only checks and report the delivered result and outstanding work. Do not "
        "start another edit, push, or newly discovered work stream in this turn; the "
        "user chooses whether to continue in a later turn.\n"
        if isinstance(boundary, dict)
        and boundary.get("turn_id") == state.get("_current_turn_id")
        else ""
    )
    guidance = planning + post_delivery_checkpoint
    return f"\n<execution_guidance>\n{guidance}</execution_guidance>" if guidance else ""


def note_execution_budget_iteration(state: dict[str, Any]) -> str:
    """Count one model iteration without imposing an artificial target."""
    from tars.agentic.usage.execution_budget import turn_iterations_used

    budget = state.get("_execution_budget")
    if not isinstance(budget, dict):
        return ""
    used = turn_iterations_used(budget) + 1
    budget["iterations_used"] = max(0, int(budget.get("iterations_used") or 0)) + 1
    budget["turn_iterations_used"] = used
    return ""
