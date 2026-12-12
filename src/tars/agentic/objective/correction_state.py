from __future__ import annotations

import hashlib
import logging
from typing import Any

from tars.agentic.objective.conversation_transition import (
    active_constraint_refs,
    active_constraint_texts,
    transition_for_current_user,
    validate_conversation_transition,
)
from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.agentic")

def _first_non_empty_line(text: str) -> str:
    for line in text.strip().splitlines():
        value = line.strip()
        if value:
            return value
    return ""


def _transition_key(state: dict[str, Any], user_text: str) -> str:
    turn_id = state.get("_current_turn_id")
    digest = hashlib.sha256(user_text.encode("utf-8")).hexdigest()[:16]
    return f"{turn_id if isinstance(turn_id, int) else 'unknown'}:{digest}"


def _active_constraints(state: dict[str, Any]) -> list[dict[str, Any]]:
    constraints = state.get("_canonical_constraints")
    if not isinstance(constraints, list):
        return []
    return [
        dict(item)
        for item in constraints
        if isinstance(item, dict) and item.get("status") == "active"
    ]


def apply_canonical_transition(
    state: dict[str, Any],
    *,
    user_text: str,
    seed_objective: str,
) -> bool:
    """Atomically reconcile canonical state for a classified correction or pivot.

    The transition ledger is the source of truth; narrative summaries are derived
    cache entries and may not overwrite this revision.
    """
    transition = transition_for_current_user(state, user_text)
    if transition is None or transition.intent not in {"correction", "scope_change", "new_task"}:
        return False
    key = _transition_key(state, user_text)
    previous = state.get("_canonical_correction_transition")
    if isinstance(previous, dict) and previous.get("idempotency_key") == key:
        return True
    validate_conversation_transition(transition, state)

    old_main = str(state.get("main_objective") or "").strip()
    old_current = str(state.get("current_objective") or "").strip()
    revision = int(state.get("_canonical_state_revision") or 0) + 1
    replaces_objective = transition.objective_update == "replace"
    main_objective = seed_objective if replaces_objective and seed_objective else old_main
    # Goal continuity does not require retaining instructions the user has reversed.
    if transition.intent == "correction" and transition.reconciled_main_objective.strip():
        main_objective = transition.reconciled_main_objective.strip()
    current_objective = main_objective or old_current
    old_constraints = state.get("_canonical_constraints")
    if isinstance(old_constraints, list):
        ledger = [dict(item) for item in old_constraints if isinstance(item, dict)]
    else:
        ledger = []
    active_constraints = _active_constraints(state)
    # Keep compatible instructions; explicit semantic removals remain in the audit ledger.
    retired_constraints = set(transition.superseded_constraints)
    refs = active_constraint_refs(state)
    retired_constraints.update(refs[ref] for ref in transition.superseded_constraint_refs)
    inherited_constraints = (
        [text for text in active_constraint_texts(state) if text not in retired_constraints]
        if transition.objective_update == "preserve_main"
        else []
    )
    constraints = inherited_constraints + [user_text.strip()]
    if transition.intent == "correction":
        # Extraction is optional: retain objective-only requirements before replacement.
        # Bind exclusions to this correction so later requests cannot revive them.
        constraints.extend(
            "Retain only the portions compatible with this correction: "
            + user_text.strip()
            + ". Reversed portions no longer apply. Prior objective: " + objective
            for objective in dict.fromkeys((old_main, old_current))
            if objective
        )
    constraints.extend(
        item.strip()
        for item in transition.response_constraints
        if isinstance(item, str) and item.strip()
    )
    constraints = list(dict.fromkeys(constraints))
    retains_constraints = transition.intent in {"correction", "scope_change", "new_task"}
    if retains_constraints:
        for item in ledger:
            if item.get("status") == "active":
                item["status"] = "superseded"
                item["superseded_by_revision"] = revision
        ledger.append({
            "revision": revision,
            "status": "active",
            "source_user_text": user_text[:2000],
            "constraints": constraints,
            "retired_constraints": sorted(retired_constraints),
            "retired_constraint_refs": transition.superseded_constraint_refs,
            "turn_id": state.get("_current_turn_id"),
        })

    old_tasks = state.get("_task_list")
    if isinstance(old_tasks, dict):
        tasks = {
            str(task_id): dict(task)
            for task_id, task in old_tasks.items()
            if isinstance(task, dict)
        }
    else:
        tasks = {}
    reconcile_tasks = transition.intent == "correction" or replaces_objective
    if reconcile_tasks:
        for task in tasks.values():
            if task.get("status") not in {"completed", "cancelled", "superseded"}:
                task["status"] = "superseded"
                task["superseded_by_revision"] = revision

    record = {
        "revision": revision,
        "idempotency_key": key,
        "turn_id": state.get("_current_turn_id"),
        "intent": transition.intent,
        "objective_update": transition.objective_update,
        "source_user_text": user_text[:2000],
        "previous_main_objective": old_main,
        "previous_current_objective": old_current,
        "main_objective": main_objective,
        "current_objective": current_objective,
        "active_constraints": constraints if retains_constraints else [],
        "retired_constraints": sorted(retired_constraints),
        "retired_constraint_refs": transition.superseded_constraint_refs,
        "superseded_constraint_revisions": [item.get("revision") for item in active_constraints],
    }
    updates: dict[str, Any] = {
        "main_objective": main_objective,
        "current_objective": current_objective,
        "_canonical_constraints": ledger,
        "_canonical_correction_transition": record,
        "_canonical_state_revision": revision,
        "_canonical_transition_turn_id": state.get("_current_turn_id"),
    }
    if reconcile_tasks:
        updates["_task_list"] = tasks
        updates["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    state.update(updates)
    if reconcile_tasks:
        signal_sse = turn_resources(state).signal_sse
        if callable(signal_sse):
            signal_sse()
    _log.info("canonical transition revision=%d intent=%s", revision, transition.intent)
    return True


def seed_objective_for_turn(state: dict[str, Any], user_text: str) -> tuple[str, str]:
    """Update objective metadata for a new turn and return previous/seed values."""
    previous_objective = str(state.get("current_objective") or "").strip()
    seed_objective = _first_non_empty_line(user_text)[:200]
    transition = transition_for_current_user(state, user_text)
    if (
        state.get("main_objective")
        and (transition is None or transition.intent in {"uncertain", "unclassified"})
    ) or isinstance(state.get("pending_tool"), dict):
        return previous_objective, ""
    if apply_canonical_transition(state, user_text=user_text, seed_objective=seed_objective):
        return previous_objective, seed_objective
    if seed_objective and not state.get("_inherited_question_pause_chain"):
        from tars.agentic.objective.conversation_transition import transition_preserves_main_objective

        preserve_main = bool(state.get("main_objective")) and (
            transition_preserves_main_objective(state, user_text)
        )
        if not preserve_main:
            old_main = str(state.get("main_objective") or "").strip()
            if old_main and old_main != seed_objective:
                from tars.skills.runtime_state import clear_sticky_active_skills

                clear_sticky_active_skills(state)
            state["main_objective"] = seed_objective
        state["current_objective"] = seed_objective
    return previous_objective, seed_objective


def reset_task_list_for_new_objective(
    state: dict[str, Any], *, user_text: str, previous_objective: str, seed_objective: str,
    has_pending_resume: bool,
) -> None:
    """Retain tasks unless the user has positively replaced the objective."""
    transition = transition_for_current_user(state, user_text)
    if transition is None or transition.intent in {"uncertain", "unclassified"}:
        return
    if state.get("_canonical_transition_turn_id") == state.get("_current_turn_id"):
        return
    from tars.agentic.objective.conversation_transition import transition_preserves_main_objective

    if (
        has_pending_resume
        or state.get("_inherited_question_pause_chain")
        or transition_preserves_main_objective(state, user_text)
    ):
        return
    if not previous_objective or not seed_objective or previous_objective == seed_objective:
        return
    task_list = state.get("_task_list")
    if not isinstance(task_list, dict) or not task_list:
        return
    state["_task_list"] = {}
    state["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    signal_sse = turn_resources(state).signal_sse
    if callable(signal_sse):
        signal_sse()
    _log.info("turn start: cleared %d stale task(s) after objective changed", len(task_list))


def format_canonical_correction_context(state: dict[str, Any]) -> str:
    """Render only active canonical constraints for every model prompt."""
    active = _active_constraints(state)
    if not active:
        return ""
    revision = int(state.get("_canonical_state_revision") or 0)
    main = str(state.get("main_objective") or "").strip()
    current = str(state.get("current_objective") or "").strip()
    lines = [
        "<canonical_correction_state priority='HIGHEST'>",
        f"revision: {revision}",
        f"main_objective: {main}",
        f"current_objective: {current}",
        "Active user corrections below override contradictory task lists and session summaries.",
    ]
    for item in active:
        for constraint in item.get("constraints") or []:
            if isinstance(constraint, str) and constraint.strip():
                lines.append(f"- {constraint.strip()}")
    lines.append("</canonical_correction_state>")
    return "\n".join(lines)
