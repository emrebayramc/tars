"""Recover the originating local step for each currently inherited instruction."""
from __future__ import annotations

from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    ResolveInterpretation,
)


def local_constraint_origins(tree, root_id, constraints):
    from tars.agentic.objective.objective_local_scope_history import local_scope_root

    wanted = {text.strip() for text in constraints if text.strip()}
    origins = {}
    previous = set()
    interpretations = {
        item.source.turn_id: item.user_text
        for item in getattr(tree, "interpretations", {}).values()
    }
    for index, receipt in enumerate(getattr(tree, "history", ())):
        operation = receipt.operation
        transition = operation.intake_transition or {}
        actions = operation.action.actions if isinstance(operation.action, ChangeSet) else [
            operation.action
        ]
        if transition.get("local_scope_retired") and any(
            isinstance(action, ResolveInterpretation) and action.resolution == "correction"
            and action.revision is not None and action.revision.node_id == root_id
            for action in actions
        ):
            previous = set()
        if local_scope_root(tree, index) != root_id:
            continue
        focus = next((action for action in reversed(actions)
                      if isinstance(action, ChangeFocus) and action.root_id == root_id), None)
        scope = transition.get("response_constraints")
        if not isinstance(scope, list):
            continue
        present = {text.strip() for text in scope if isinstance(text, str) and text.strip()}
        step_id = focus.active_node_id if focus is not None else None
        node = tree.nodes.get(step_id)
        created = next((action.node for action in actions
                        if isinstance(action, CreateNode)
                        and action.node.id == step_id), None)
        for text in (present - previous) & wanted:
            origins[text] = {
                "turn_id": operation.source.turn_id,
                "user_request": interpretations.get(operation.source.turn_id),
                "step_id": step_id,
                "step_outcome": (node or created).outcome if (node or created) else None,
                "step_status": node.status if node else None,
            }
        previous = present
    return origins
