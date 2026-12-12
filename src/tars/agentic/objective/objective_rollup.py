"""Complete parent objectives from durable, verified child completions."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_acceptance import (
    ROLLUP_VERIFIER,
    SEMANTIC_VERIFIER,
    VERIFIER,
    digest_criterion,
    supported,
    verified_constraint_scope,
)
from tars.agentic.objective.objective_acceptance_store import AcceptanceRecord
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import ChangeSet, TransitionNode


def check_rollup_scope(tree, node):
    if node.status not in {"pending", "active", "blocked"} or tree.active_node_id not in {
        None, node.id,
    }:
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "parent completion needs no other active step",
        )
    local_scope = verified_constraint_scope(tree)
    ancestor = node
    while ancestor.parent_id is not None:
        ancestor = tree.nodes[ancestor.parent_id]
        if (ancestor.status in {"completed", "cancelled", "superseded"}
                or not set(ancestor.constraints).issubset(local_scope)):
            raise ObjectiveRuntimeError("invalid_acceptance", "ancestor blocks completion")
    if ancestor.id != tree.focused_root_id or not supported(node, local_scope):
        raise ObjectiveRuntimeError("unsupported_criteria", "completion scope is not verified")


def _same_definition(recorded, current):
    return all(getattr(recorded, field) == getattr(current, field) for field in (
        "id", "parent_id", "outcome", "criteria", "required", "source", "constraints",
    ))


def _verified_delivery_evidence(storage, tree, root, child, evidence_id):
    from tars.agentic.pull_requests.delivery_completion import DELIVERY_CRITERIA, completion_operation
    from tars.agentic.pull_requests.delivery_journal import digest

    parts = evidence_id.split(":")
    if storage.deliveries is None or len(parts) != 3 or parts[0] != "delivery":
        raise ObjectiveRuntimeError("invalid_acceptance", "child delivery evidence is invalid")
    snapshot = storage.deliveries.load(tree.session_id)
    delivery = snapshot.journal.deliveries.get(parts[1]) if snapshot is not None else None
    if (delivery is None or delivery.id != digest([
            tree.session_id, delivery.origin.turn_id, delivery.origin.call_id,
        ]) or delivery.root_id != root.id
            or delivery.origin.name != "NewPrDelivery"
            or delivery.origin.arguments.get("delivery_node_id") != child.id
            or delivery.origin.arguments.get("expected_revision") != delivery.expected_revision
            or delivery.node.status != "active"
            or not _same_definition(delivery.node, child)
            or delivery.delivery_status != "verified"
            or delivery.completion_status != "committed"
            or any(DELIVERY_CRITERIA.get(criterion.id) != criterion.description
                   for criterion in child.criteria)):
        raise ObjectiveRuntimeError("invalid_acceptance", "child delivery evidence is invalid")
    operation = completion_operation(tree.session_id, delivery)
    receipt = next((item for item in tree.history
                    if item.operation.id == operation.id), None)
    if (receipt is None or receipt.operation != operation
            or receipt.revision != delivery.committed_revision
            or operation.action.actions[0].evidence_id != evidence_id
            or operation.action.actions[-1].completion_evidence != child.completion_evidence
            or evidence_id not in child.evidence_ids):
        raise ObjectiveRuntimeError("invalid_acceptance", "child delivery receipt is invalid")
    return {
        "evidence_id": evidence_id, "verifier": "verified-pr-delivery:v1",
        "source": "NewPrDelivery",
    }


def _completed_children(storage, tree, node):
    root = node
    while root.parent_id is not None:
        root = tree.nodes[root.parent_id]
    children = [child for child in tree.nodes.values()
                if child.parent_id == node.id and child.required
                and child.status != "superseded"]
    if not children:
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "no required child completions establish this parent",
        )
    if any(child.status != "completed" for child in children):
        raise ObjectiveRuntimeError("unfinished_children", "required child work remains")
    claims = []
    for child in children:
        accepted = []
        delivery_sources = {}
        for criterion in child.criteria:
            evidence = child.completion_evidence.get(criterion.id) or []
            if not evidence or any(not item.startswith(("acceptance:", "delivery:"))
                                   for item in evidence):
                raise ObjectiveRuntimeError(
                    "invalid_acceptance", "child completion lacks verified evidence",
                )
            sources = []
            for item in evidence:
                if item.startswith("delivery:"):
                    if item not in delivery_sources:
                        delivery_sources[item] = _verified_delivery_evidence(
                            storage, tree, root, child, item,
                        )
                    sources.append(delivery_sources[item])
                    continue
                record_id = item.removeprefix("acceptance:")
                record = storage.acceptances.load(tree.session_id, record_id)
                origin = record.evidence_origin if record is not None else {}
                if record is not None and record.verifier == ROLLUP_VERIFIER:
                    expected_names, expected_statuses = {"CompletedChildren"}, {
                        "pending", "active", "blocked",
                    }
                elif record is not None and record.verifier == SEMANTIC_VERIFIER:
                    expected_names, expected_statuses = {"Read", "Shell"}, {"active"}
                else:
                    expected_names, expected_statuses = {"Read"}, {"active"}
                if (record is None or record.id != record_id
                        or record.session_id != tree.session_id
                        or record.root_id != root.id
                        or record.node.id != child.id
                        or record.node.status not in expected_statuses
                        or not _same_definition(record.node, child)
                        or record.criterion_id != criterion.id
                        or record.verifier not in {
                            VERIFIER, SEMANTIC_VERIFIER, ROLLUP_VERIFIER,
                        }
                        or record.revision >= tree.revision
                        or origin.get("session_id") != tree.session_id
                        or origin.get("revision") != record.revision
                        or origin.get("name") not in expected_names
                        or not origin.get("turn_id") or not origin.get("call_id")
                        or sha256(record.artifact_content.encode()).hexdigest()
                        != record.artifact_sha256):
                    raise ObjectiveRuntimeError(
                        "invalid_acceptance", "child acceptance is missing or out of scope",
                    )
                sources.append({
                    "record_id": record_id, "verifier": record.verifier,
                    "source": record.evidence_origin.get("name"),
                })
            accepted.append({
                "id": criterion.id, "description": criterion.description,
                "evidence": sources,
            })
        claims.append({"node_id": child.id, "accepted_criteria": accepted})
    return claims


def _prior_operation(tree, source, trusted_operation):
    if trusted_operation is not None:
        return trusted_operation
    return next((receipt.operation for receipt in tree.history
                 if receipt.operation.source == source), None)


def _prior_record_ids(prior, node, update, source):
    if prior.source != source or prior.expected_revision != update.expected_revision:
        raise ObjectiveRuntimeError("revision_conflict", "completion scope changed")
    if not isinstance(prior.action, ChangeSet):
        raise ObjectiveRuntimeError("invalid_acceptance", "completion call was reused")
    transitions = [item for item in prior.action.actions
                   if isinstance(item, TransitionNode) and item.node_id == node.id
                   and item.status == "completed"]
    if len(transitions) != 1:
        raise ObjectiveRuntimeError("invalid_acceptance", "completion call was reused")
    evidence = transitions[0].completion_evidence
    if set(evidence) != {criterion.id for criterion in node.criteria}:
        raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance is incomplete")
    ids = []
    for criterion in node.criteria:
        values = evidence[criterion.id]
        if len(values) != 1 or not values[0].startswith("acceptance:"):
            raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance is incomplete")
        ids.append(values[0].removeprefix("acceptance:"))
    return ids


def rollup_record_ids(update, storage, tree, source, state, *, trusted_operation=None):
    if len(update.actions) != 1:
        raise ObjectiveRuntimeError("invalid_acceptance", "completion must be the sole action")
    action = update.actions[0]
    node = tree.nodes.get(action.node_id)
    if node is None or storage.acceptances is None:
        raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance is unavailable")
    prior = _prior_operation(tree, source, trusted_operation)
    if prior is None:
        if tree.revision != update.expected_revision:
            raise ObjectiveRuntimeError(
                "revision_conflict", "refresh the Objective Tree projection",
            )
        check_rollup_scope(tree, node)
    claims = _completed_children(storage, tree, node)
    content = json.dumps({"parent_id": node.id, "children": claims},
                         ensure_ascii=False, sort_keys=True)
    if len(content) > 32000:
        raise ObjectiveRuntimeError("unsupported_criteria", "child evidence exceeds roll-up scope")
    if prior is not None:
        ids = _prior_record_ids(prior, node, update, source)
        for record_id in ids:
            record = storage.acceptances.load(tree.session_id, record_id)
            if (record is None or record.id != record_id
                    or record.verifier != ROLLUP_VERIFIER
                    or not _same_definition(record.node, node)
                    or record.artifact_content != content):
                raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance changed")
        return ids
    record_ids = []
    for criterion in node.criteria:
        if digest_criterion(criterion):
            raise ObjectiveRuntimeError(
                "unsupported_criteria", "a Read digest needs direct evidence",
            )
        record = AcceptanceRecord(
            session_id=tree.session_id, revision=tree.revision,
            root_id=tree.focused_root_id, node=node,
            evidence_origin={
                "session_id": tree.session_id, "turn_id": source.turn_id,
                "call_id": source.call_id, "revision": tree.revision,
                "name": "CompletedChildren",
            },
            artifact_sha256=sha256(content.encode()).hexdigest(), artifact_content=content,
            verifier=ROLLUP_VERIFIER, criterion_id=criterion.id,
        )
        existing = storage.acceptances.load(tree.session_id, record.id)
        if existing is None:
            storage.acceptances.put(record)
        elif existing != record:
            raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance changed")
        record_ids.append(record.id)
    return record_ids
