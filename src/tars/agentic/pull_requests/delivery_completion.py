"""Trusted delivery acceptance and immutable, exact-origin completion operations."""

from __future__ import annotations

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    AttachEvidence,
    ChangeSet,
    Operation,
    Source,
    TransitionNode,
)
from tars.agentic.objective.objective_tool import _trusted_turn
from tars.agentic.pull_requests.delivery_journal import digest

# Exact reserved criteria avoid treating arbitrary semantic goals as PR acceptance.
DELIVERY_CRITERIA = {
    "new_pr_delivery": (
        "Validation passed; intended changes committed, pushed, and verified in an open PR; "
        "checkout clean."
    ),
}


def validate_link(tree, node_id, expected_revision):
    node = tree.nodes.get(node_id)
    if (
        type(expected_revision) is not int
        or tree.revision != expected_revision
        or node is None
        or tree.active_node_id != node_id
        or node.status != "active"
    ):
        raise ObjectiveRuntimeError("revision_conflict", "active delivery node/revision mismatch")
    if node.constraints:
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "delivery constraints need trusted checks"
        )
    if not node.criteria or any(
        DELIVERY_CRITERIA.get(c.id) != c.description for c in node.criteria
    ):
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "unsupported delivery criterion mapping"
        )
    ancestor = node
    while ancestor.parent_id is not None:
        ancestor = tree.nodes[ancestor.parent_id]
        if ancestor.constraints or ancestor.status in {
            "blocked",
            "completed",
            "cancelled",
            "superseded",
        }:
            raise ObjectiveRuntimeError(
                "unsupported_criteria", "ancestor constraints or lifecycle block delivery"
            )
    if ancestor.id != tree.focused_root_id:
        raise ObjectiveRuntimeError("revision_conflict", "delivery outside focused root")
    for child in tree.nodes.values():
        parent = child.parent_id
        while parent is not None:
            if parent == node_id and child.required and child.status != "completed":
                raise ObjectiveRuntimeError(
                    "unfinished_children", "required delivery children unfinished"
                )
            parent = tree.nodes[parent].parent_id
    return node


def verified_facts(delivery):
    """Derive acceptance from structured receipts, not persisted success flags."""
    from tars.agentic.pull_requests.delivery_reconciliation import effective_stages

    delivery = delivery.model_copy(update={"stages": effective_stages(delivery)})
    required = {
        "repository",
        "origin",
        "initial_head",
        "checkout_branch",
        "unstaged",
        "staged",
        "untracked",
        "validation",
        "diff_check",
        "staged_diff_check",
        "post_validation_status",
        "stage",
        "commit",
        "local_head",
        "push",
        "remote_head",
        "pr_create",
        "pr_head",
        "final_head",
        "working_tree",
        "commit_paths",
    }
    if not required.issubset(delivery.stages):
        raise ObjectiveRuntimeError("delivery_unknown", "delivery verification receipts incomplete")
    outputs = {}
    for name, stage in delivery.stages.items():
        receipt = stage.receipt
        if (
            stage.phase != "settled"
            or not isinstance(receipt, dict)
            or type(receipt.get("returncode")) is not int
            or receipt["returncode"] != 0
            or not isinstance(receipt.get("stdout"), str)
            or not isinstance(receipt.get("stderr"), str)
            or digest(receipt) != stage.receipt_digest
            or not stage.finished_at
        ):
            raise ObjectiveRuntimeError("delivery_unknown", "unverified stage receipt")
        outputs[name] = receipt["stdout"].rstrip("\r\n")
    from tars.agentic.pull_requests.delivery_verification import verify_outputs

    return verify_outputs(delivery, outputs)


def completion_operation(sid, delivery):
    facts = verified_facts(delivery)
    evidence_id = f"delivery:{delivery.id}:{digest(facts)}"
    return Operation(
        session_id=sid,
        id=f"delivery-complete:{delivery.id}",
        expected_revision=delivery.expected_revision,
        source=Source(turn_id=delivery.origin.turn_id, call_id=delivery.origin.call_id),
        action=ChangeSet(
            actions=[
                AttachEvidence(node_id=delivery.node.id, evidence_id=evidence_id),
                TransitionNode(
                    node_id=delivery.node.id,
                    status="completed",
                    reason="verified PR delivery",
                    completion_evidence={c.id: [evidence_id] for c in delivery.node.criteria},
                ),
            ]
        ),
    )


def delivery_recovery_context(state, tree, operation, origin):
    from tars.agentic.objective.objective_storage import storage_for_state

    storage = storage_for_state(state)
    if origin is None or origin.name != "NewPrDelivery" or storage.deliveries is None:
        raise ObjectiveRuntimeError("pending_checkpoint", "originating delivery call unavailable")
    snapshot = storage.deliveries.load(tree.session_id)
    delivery_id = digest([tree.session_id, origin.turn_id, origin.call_id])
    delivery = snapshot.journal.deliveries.get(delivery_id) if snapshot else None
    if (
        delivery is None
        or delivery.origin != origin
        or completion_operation(tree.session_id, delivery) != operation
    ):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "delivery origin/receipt/operation mismatch"
        )
    _trusted_turn(state, tree, origin.turn_id)
    if not tree.mutation_allowed:
        raise ObjectiveRuntimeError("pending_interpretation", "resolve incoming turns first")
    prior = next((r for r in tree.history if r.operation.id == operation.id), None)
    if prior is None:
        validate_link(tree, delivery.node.id, delivery.expected_revision)
        if (
            tree.focused_root_id != delivery.root_id
            or tree.nodes[delivery.node.id] != delivery.node
        ):
            raise ObjectiveRuntimeError("revision_conflict", "delivery node scope changed")
    elif prior.operation != operation:
        raise ObjectiveRuntimeError("pending_checkpoint", "completion receipt changed")
    evidence = operation.action.actions[0].evidence_id
    return ValidationContext(
        source_turn_id=origin.turn_id,
        source_call_id=origin.call_id,
        known_evidence_ids=frozenset({evidence}),
        accepted_checks=frozenset(
            (delivery.node.id, c.id, evidence) for c in delivery.node.criteria
        ),
    )
