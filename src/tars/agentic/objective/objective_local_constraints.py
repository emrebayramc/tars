"""Derive the verified local-step scope from committed objective receipts."""
from __future__ import annotations

from tars.agentic.objective.objective_state import (
    ChangeSet,
    ResolveInterpretation,
)


def _pending_local_scope_operation(state, root_id):
    from tars.agentic.objective.objective_local_scope_history import local_scope_root

    if root_id is None:
        return None
    for index in range(len(state.history) - 1, -1, -1):
        receipt = state.history[index]
        operation = receipt.operation
        actions = (
            operation.action.actions if isinstance(operation.action, ChangeSet)
            else [operation.action]
        )
        if operation.intake_transition and operation.intake_transition.get("local_scope_retired"):
            if any(
                isinstance(action, ResolveInterpretation)
                and action.resolution == "correction"
                and action.revision is not None
                and action.revision.node_id == root_id for action in actions
            ):
                return None
        if local_scope_root(state, index) == root_id:
            return operation
    return None


def pending_local_scope(state, root_id):
    operation = _pending_local_scope_operation(state, root_id)
    if operation is None:
        return None
    return operation.intake_transition.get("response_constraints") or []


def pending_local_scope_partials(state, root_id):
    operation = _pending_local_scope_operation(state, root_id)
    if operation is None:
        return []
    transition = operation.intake_transition
    partials = transition.get("partially_superseded_constraints", [])
    scope = transition.get("response_constraints") or []
    if (not isinstance(scope, list) or any(not isinstance(text, str) for text in scope)
            or not isinstance(partials, list) or any(not isinstance(text, str) for text in partials)
            or len(partials) != len(set(partials)) or not set(partials).issubset(scope)):
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        raise ObjectiveRuntimeError("invalid_output", "invalid partial local scope")
    return list(dict.fromkeys(partials))


def active_step_constraints(tree, root_id):
    ancestry = []
    node = tree.nodes.get(tree.active_node_id)
    while node is not None and node.id != root_id:
        ancestry.append(node)
        node = tree.nodes.get(node.parent_id)
    return list(dict.fromkeys(
        constraint for step in reversed(ancestry) for constraint in step.constraints
    ))
