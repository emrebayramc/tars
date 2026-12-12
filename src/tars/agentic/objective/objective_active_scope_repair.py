"""Reconcile an already selected step without clearing its focus."""
from __future__ import annotations

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import ChangeFocus, ChangeSet, ReviseNode
from tars.agentic.objective.objective_tool_contract import Focus, RepairChildConstraints


def _operation(update, tree, source, scope, partials=()):
    operation = update.operation(tree.session_id, source, tree=tree, repair_recovery=True)
    actions = list(operation.action.actions)
    revision = actions[0].revision.model_copy(update={"constraints": scope})
    actions[0] = ReviseNode(revision=revision)
    transition = {
        "active_scope_repair": update.model_dump(),
        "local_scope_repair_verified": True,
        "local_step_verified": True,
        "response_constraints": scope,
        "scope_node_id": revision.node_id,
    }
    if partials:
        transition["partially_superseded_constraints"] = list(partials)
    return operation.model_copy(update={
        "action": ChangeSet(actions=actions), "intake_transition": transition,
    })


def prepare_active_scope_repair(update, tree, source, state, *, trusted_operation=None):
    actions = update.actions
    if not (len(actions) == 2 and isinstance(actions[0], RepairChildConstraints)
            and isinstance(actions[1], Focus)
            and actions[1].active_node_id == actions[0].node_id
            and actions[1].root_id == tree.focused_root_id):
        return None
    prior = trusted_operation or next(
        (receipt.operation for receipt in tree.history if receipt.operation.source == source), None,
    )
    if prior is not None:
        metadata = prior.intake_transition or {}
        scope = metadata.get("response_constraints")
        partials = metadata.get("partially_superseded_constraints", [])
        changes = prior.action.actions if isinstance(prior.action, ChangeSet) else []
        if (metadata.get("active_scope_repair") != update.model_dump()
                or metadata.get("local_scope_repair_verified") is not True
                or metadata.get("scope_node_id") != actions[0].node_id
                or not isinstance(scope, list)
                or any(not isinstance(text, str) for text in scope)
                or not isinstance(partials, list)
                or any(not isinstance(text, str) for text in partials)
                or len(partials) != len(set(partials)) or not set(partials).issubset(scope)
                or prior.session_id != tree.session_id or prior.source != source
                or prior.expected_revision != update.expected_revision
                or len(changes) != 2 or not isinstance(changes[0], ReviseNode)
                or changes[0].revision.node_id != actions[0].node_id
                or changes[0].revision.constraints != scope
                or not isinstance(changes[1], ChangeFocus)
                or changes[1].root_id != actions[1].root_id
                or changes[1].active_node_id != actions[1].active_node_id):
            raise ObjectiveRuntimeError("invalid_operation", "active scope repair call changed")
        if any(receipt.operation == prior for receipt in tree.history):
            return prior, ValidationContext(
                source_turn_id=source.turn_id, source_call_id=source.call_id,
                authorized_user_turn_ids=frozenset({source.turn_id}),
            )
    node = tree.nodes.get(actions[0].node_id)
    if node is None or node.status != "active" or node.id != tree.active_node_id:
        if prior is not None:
            raise ObjectiveRuntimeError("invalid_operation", "active scope repair changed")
        return None
    latest = next(reversed(tree.interpretations.values()), None)
    if (latest is None or latest.source.turn_id != source.turn_id or latest.status != "applied"
            or (node.source.turn_id != source.turn_id
                and not tree.has_local_admission(source.turn_id))):
        raise ObjectiveRuntimeError(
            "invalid_operation", "active scope repair must follow the selected user step",
        )
    if prior is not None:
        if _operation(update, tree, source, scope, partials) != prior:
            raise ObjectiveRuntimeError("invalid_operation", "active scope repair changed")
        operation = prior
    else:
        raise ObjectiveRuntimeError(
            "invalid_operation", "active scope repair requires primary-agent admission",
        )
    return operation, ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset({source.turn_id}),
    )
