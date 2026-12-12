"""Retain the selected work's settled outcome without keeping it executable."""
from __future__ import annotations

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError


def request_step_node(tree, scope):
    from tars.agentic.objective.objective_work_view import node_root_id

    request_id = scope.get("request_step_id")
    if request_id != tree.focused_root_id and node_root_id(tree, request_id) == tree.focused_root_id:
        return tree.nodes.get(request_id)
    step = tree.nodes.get(tree.active_node_id) or settled_work_node(tree)
    return step if step and step.parent_id is not None else None


def settled_work_node(tree):
    if tree.active_node_id is not None:
        return None
    for receipt in reversed(tree.history):
        metadata = receipt.operation.intake_transition or {}
        if (metadata.get("root_id") != tree.focused_root_id
                or "settled_work_node_id" not in metadata):
            continue
        node_id = metadata["settled_work_node_id"]
        if node_id is None:
            return None
        node = tree.nodes.get(node_id)
        if node is None:
            raise ObjectiveRuntimeError("invalid_operation", "settled work is unavailable")
        ancestor = node
        while ancestor.parent_id is not None:
            ancestor = tree.nodes[ancestor.parent_id]
        if ancestor.id != tree.focused_root_id:
            raise ObjectiveRuntimeError("invalid_operation", "settled work belongs to another root")
        return node if node.status in {"completed", "blocked", "superseded", "cancelled"} else None
    return None
