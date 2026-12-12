"""Read-only work identity and completion receipts, shared by lookup and diagnostics."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import TransitionNode


class ObjectiveContractError(ObjectiveRuntimeError):
    """An unchanged contract rejection with actionable, structured source state."""

    def __init__(self, status, message, **details):
        self.details = details
        super().__init__(status, json.dumps(
            {"code": status, "message": message, **details}, ensure_ascii=False,
        ))


def node_root_id(tree, node_id):
    node = tree.nodes.get(node_id)
    if node is None:
        return None
    while node.parent_id is not None:
        node = tree.nodes[node.parent_id]
    return node.id


def node_summary(node):
    return {
        "id": node.id, "parent_id": node.parent_id, "status": node.status,
        "required": node.required, "outcome": node.outcome,
        "source_turn_id": node.source.turn_id,
    }


def completion_receipt(tree, node_id):
    from tars.agentic.objective.objective_local_scope_history import _actions

    for receipt in reversed(tree.history):
        if node_id not in receipt.affected_node_ids:
            continue
        for action in reversed(list(_actions(receipt.operation.action))):
            if (isinstance(action, TransitionNode) and action.node_id == node_id
                    and action.status == "completed"):
                result = {
                    "revision": receipt.revision,
                    "source": receipt.operation.source.model_dump(),
                    "reason": action.reason,
                    "completion_evidence": action.completion_evidence,
                }
                metadata = receipt.operation.intake_transition or {}
                original = next((
                    item for item in (metadata.get("primary_update") or {}).get("actions") or []
                    if item.get("kind") == "complete_node" and item.get("node_id") == node_id
                ), None)
                if original is not None:
                    result["observed_call_ids_by_criterion"] = original.get("evidence_by_criterion") or {}
                return result
    return None


def node_detail(tree, node):
    return {
        **node_summary(node), "criteria": [item.model_dump() for item in node.criteria],
        "constraints": list(node.constraints), "evidence_ids": list(node.evidence_ids),
        "completion_evidence": node.completion_evidence,
        "completion_receipt": completion_receipt(tree, node.id),
    }


def completion_error(
    tree, node_id, issue, message, *, status="invalid_acceptance",
    expected_criterion_ids=None, **details,
):
    node = tree.nodes.get(node_id)
    return ObjectiveContractError(
        status, message, issue=issue, revision=tree.revision, node_id=node_id,
        node_status=node.status if node is not None else None,
        active_node_id=tree.active_node_id,
        expected_criterion_ids=(
            expected_criterion_ids if expected_criterion_ids is not None else
            [item.id for item in node.criteria] if node else []
        ),
        completion_receipt=completion_receipt(tree, node_id) if node else None,
        **details,
    )
