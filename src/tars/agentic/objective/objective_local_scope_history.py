"""Identify the root of a committed local scope, including legacy blocked intake."""
from __future__ import annotations

from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    ResolveInterpretation,
    ResolveNewObjective,
)


def _actions(action):
    if isinstance(action, ChangeSet):
        for part in action.actions:
            yield from _actions(part)
    else:
        yield action
        if isinstance(action, ResolveInterpretation):
            yield from action.changes


def local_scope_root(tree, index):
    operation = tree.history[index].operation
    transition = operation.intake_transition or {}
    if not any(transition.get(flag) is True for flag in (
        "local_step_verified", "primary_turn", "primary_scope_update",
    )):
        return None
    actions = list(_actions(operation.action))
    focus = next((part for part in reversed(actions) if isinstance(part, ChangeFocus)), None)
    if focus is not None:
        return focus.root_id
    if not (
        operation.source.call_id is None
        and isinstance(operation.action, ResolveInterpretation)
        and operation.action.resolution == "continuation"
        and transition.get("semantic_verified") is True
        and transition.get("answer_only") is False
    ):
        return None
    for receipt in reversed(tree.history[:index]):
        for part in reversed(list(_actions(receipt.operation.action))):
            if isinstance(part, ChangeFocus):
                return part.root_id
            if isinstance(part, ResolveNewObjective):
                return part.root.id
    return None
