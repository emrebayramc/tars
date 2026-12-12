"""Recover admitted planning operations without running a newer translator."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    AttachEvidence,
    ChangeFocus,
    ChangeSet,
    CreateNode,
    RecordConstraints,
    ReviseNode,
    SelectChecklist,
    TransitionNode,
)
from tars.agentic.objective.objective_tool_contract import (
    CompleteNode,
    CreateChild,
    CreateRoot,
    SetUserConstraints,
    TreeUpdate,
)


def _recorded_scope(update, tree, source, operation):
    if not isinstance(operation.action, ChangeSet):
        raise ObjectiveRuntimeError("pending_checkpoint", "planning checkpoint is not a changeset")
    parents = {key: node.parent_id for key, node in tree.nodes.items()}
    roots = {action.id for action in update.actions if isinstance(action, CreateRoot)}
    creations = {
        action.id: action for action in update.actions if isinstance(action, (CreateRoot, CreateChild))
    }
    root_id = tree.focused_root_id

    def in_root(node_id):
        seen = set()
        while node_id in parents and node_id not in seen:
            seen.add(node_id)
            parent = parents[node_id]
            if parent is None:
                return node_id == root_id
            node_id = parent
        return False

    completed = {}
    constraint_declarations = sum(isinstance(action, SetUserConstraints) for action in update.actions)
    for action in operation.action.actions:
        if isinstance(action, CreateNode):
            request = creations.get(action.node.id)
            parent = request.parent_id if isinstance(request, CreateChild) else None
            if (request is None or action.node.source != source
                    or action.node.parent_id != parent):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded creation changed scope")
            if parent is None:
                if action.node.id not in roots:
                    raise ObjectiveRuntimeError("pending_checkpoint", "unrequested root creation")
                root_id = action.node.id
            elif not in_root(parent):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded child is outside the root")
            parents[action.node.id] = parent
        elif isinstance(action, ChangeFocus):
            if action.root_id != root_id or (
                action.active_node_id is not None and not in_root(action.active_node_id)
            ):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded focus is outside the root")
        elif isinstance(action, SelectChecklist):
            if action.root_id != root_id or any(not in_root(key) for key in action.node_ids):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded checklist changed scope")
        elif isinstance(action, RecordConstraints):
            if not constraint_declarations or action.root_id != root_id:
                raise ObjectiveRuntimeError("pending_checkpoint", "unrequested constraint receipt")
            constraint_declarations -= 1
        elif isinstance(action, (ReviseNode, TransitionNode, AttachEvidence)):
            node_id = action.revision.node_id if isinstance(action, ReviseNode) else action.node_id
            if not in_root(node_id):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded mutation is outside the root")
            if isinstance(action, TransitionNode) and action.status == "completed":
                if node_id in completed:
                    raise ObjectiveRuntimeError("pending_checkpoint", "duplicate recorded completion")
                completed[node_id] = action
        else:
            raise ObjectiveRuntimeError("pending_checkpoint", "unsupported recorded planning action")
    if (operation.intake_transition or {}).get("root_id") != root_id:
        raise ObjectiveRuntimeError("pending_checkpoint", "recorded root identity changed")
    return completed


def recover_primary_update(update, tree, source, state, operation):
    metadata = operation.intake_transition or {}
    expected_ids = {
        "tool-tree:" + sha256(json.dumps(
            [tree.session_id, source.turn_id, source.call_id],
        ).encode()).hexdigest(),
        "primary-constraints:" + sha256(
            f"{tree.session_id}:{source.turn_id}:{source.call_id}".encode(),
        ).hexdigest(),
    }
    if (operation.session_id != tree.session_id or operation.source != source
            or operation.id not in expected_ids
            or operation.expected_revision != update.expected_revision
            or metadata.get("primary_scope_update") is not True
            or TreeUpdate.model_validate(metadata.get("primary_update")) != update):
        raise ObjectiveRuntimeError("pending_checkpoint", "original planning request changed")
    context = ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset({source.turn_id}),
    )
    if any(receipt.operation == operation for receipt in tree.history):
        return operation, context

    # The checkpoint contains admitted mutations, not permission to invent evidence.
    # Check their scope and rebuild completion bindings from actual observations.
    completed = _recorded_scope(update, tree, source, operation)
    requests = {
        action.node_id: action for action in update.actions if isinstance(action, CompleteNode)
    }
    if len(requests) != sum(isinstance(action, CompleteNode) for action in update.actions):
        raise ObjectiveRuntimeError("pending_checkpoint", "duplicate completion request")
    if set(completed) != set(requests):
        raise ObjectiveRuntimeError("pending_checkpoint", "recorded completion does not match the request")
    from tars.agentic.primary.primary_work_completion import completion_bindings

    observations, checks = {}, set()
    for node_id, request in requests.items():
        creations = [
            change.node for change in operation.action.actions
            if isinstance(change, CreateNode) and change.node.id == node_id
        ]
        revisions = [
            change.revision for change in operation.action.actions
            if isinstance(change, ReviseNode) and change.revision.node_id == node_id
        ]
        recorded_terminal_evidence = {
            criterion: completed[node_id].completion_evidence.get(criterion)
            for criterion, calls in request.evidence_by_criterion.items() if not calls
        }
        evidence, observed, accepted = completion_bindings(
            request, tree, state,
            criteria=(revisions[-1].criteria if revisions else creations[0].criteria
                      if creations else None),
            recorded_terminal_evidence=recorded_terminal_evidence,
            recorded_observations=metadata.get("primary_completion_observations"),
        )
        if completed[node_id].completion_evidence != evidence:
            raise ObjectiveRuntimeError("pending_checkpoint", "recorded completion evidence changed")
        observations.update(observed)
        checks.update(accepted)
    return operation, ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset({source.turn_id}),
        known_evidence_ids=frozenset(observations), accepted_checks=frozenset(checks),
    )
