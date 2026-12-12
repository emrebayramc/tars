"""Compile ordered planning actions on isolated state, then commit them once."""
from __future__ import annotations

from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import ChangeFocus, ChangeSet
from tars.agentic.objective.objective_tool_contract import (
    CompleteNode,
    CreateRoot,
    Focus,
    ReconcileRoot,
    RetireChild,
    SetUserConstraints,
    Transition,
)


def prepare_contract_update(update, tree, source, state, prepare_plan):
    from tars.agentic.primary.primary_constraints import prepare_constraint_selection, work_constraint_records

    if update.expected_revision != tree.revision:
        from tars.agentic.objective.objective_work_view import ObjectiveContractError

        raise ObjectiveContractError(
            "revision_conflict", "refresh the Objective Tree projection",
            expected_revision=update.expected_revision, committed_revision=tree.revision,
            update_applied=False,
        )
    update.validate_repairs(tree)
    plan = [action for action in update.actions if not isinstance(action, SetUserConstraints)]
    focuses = [
        action if isinstance(action, Focus) else Focus(
            kind="change_focus", root_id=tree.focused_root_id, active_node_id=action.node_id,
        )
        for action in plan
        if isinstance(action, Focus) or isinstance(action, Transition) and action.status == "active"
    ]
    if len(focuses) > 1:
        raise ObjectiveRuntimeError("invalid_operation", "select one final focus per update")
    reconciles = [action for action in plan if isinstance(action, ReconcileRoot)]
    if reconciles and (len(reconciles) != 1 or plan[0] is not reconciles[0]):
        raise ObjectiveRuntimeError("invalid_operation", "reconcile the root first")
    for kind in (CompleteNode, RetireChild):
        ids = [action.node_id for action in plan if isinstance(action, kind)]
        if len(ids) != len(set(ids)):
            raise ObjectiveRuntimeError("invalid_operation", "settle each node once")

    candidate, scoped_state = tree, dict(state)
    operations, contexts = [], []
    metadata, instructions, observations, focus_constraints = {}, {}, {}, {}
    for index, action in enumerate(update.actions):
        part = update.model_copy(update={
            "expected_revision": candidate.revision, "actions": [action],
        })
        if isinstance(action, SetUserConstraints):
            operation, context = prepare_constraint_selection(part, candidate, source, scoped_state)
        else:
            operation, context = prepare_plan(
                part, candidate, source, scoped_state,
                focus_hint=focuses[0] if focuses else None, repairs_verified=True,
            )
        # Virtual receipts let later actions use the existing reducer and source
        # lookup paths. They are never published or persisted as separate commits.
        virtual = operation.model_copy(update={"id": f"{operation.id}:stage:{index}"})
        reduction = reduce_objective_state(candidate, virtual, context)
        if reduction.status != "applied":
            raise ObjectiveRuntimeError(reduction.status, reduction.error)
        candidate = reduction.state
        operations.append(operation)
        contexts.append(context)
        details = operation.intake_transition or {}
        for mutation in operation.action.actions:
            if isinstance(mutation, ChangeFocus) and mutation.active_node_id is not None:
                focus_constraints[mutation.active_node_id] = list(
                    details.get("response_constraints") or [],
                )
        metadata.update(details)
        observations.update(details.get("primary_completion_observations") or {})
        instructions.update({
            entry["id"]: entry for entry in details.get("prior_instructions") or []
        })
        scoped_state["_primary_turn_scope"] = {
            **state["_primary_turn_scope"], **details,
        }

    metadata.update(
        primary_update=update.model_dump(), prior_instructions=list(instructions.values()),
        primary_focus_constraints=focus_constraints,
    )
    if any(isinstance(action, SetUserConstraints) for action in update.actions):
        metadata["constraints_selected"] = True
    if observations:
        metadata["primary_completion_observations"] = observations
    if any(isinstance(action, CreateRoot) for action in plan):
        metadata["control_only_successor"] = update.control_only_successor
    if reconciles:
        metadata["root_reconciliation"] = update.model_dump()
    if "retire_node" in metadata:
        metadata["retire_node"] = update.model_dump()
    if candidate.active_node_id is not None:
        metadata.pop("settled_work_node_id", None)
    before, after = work_constraint_records(tree), work_constraint_records(candidate)
    metadata["work_constraint_updates"] = {
        "removed": sorted(before.keys() - after.keys()),
        "records": [record for identity, record in after.items() if before.get(identity) != record],
    }
    previous = next((
        receipt.operation for receipt in reversed(tree.history)
        if receipt.operation.source.turn_id == source.turn_id
        and any((receipt.operation.intake_transition or {}).get(flag) is True
                for flag in ("primary_turn", "primary_scope_update"))
    ), None)
    metadata["prior_scope_id"] = previous.id if previous is not None else None
    primary = next((operation for action, operation in zip(update.actions, operations)
                    if not isinstance(action, SetUserConstraints)), operations[0])
    return primary.model_copy(update={
        "expected_revision": update.expected_revision,
        "action": ChangeSet(actions=[
            action for operation in operations for action in operation.action.actions
        ]),
        "intake_transition": metadata,
    }), ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset().union(
            *(context.authorized_user_turn_ids for context in contexts),
        ),
        known_evidence_ids=frozenset().union(
            *(context.known_evidence_ids for context in contexts),
        ),
        accepted_checks=frozenset().union(
            *(context.accepted_checks for context in contexts),
        ),
    )
