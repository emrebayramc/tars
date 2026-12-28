"""Structural admission of visible primary-agent planning decisions."""
from __future__ import annotations

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_tool_contract import (
    CompleteNode,
    CreateRoot,
    Focus,
    ReconcileRoot,
    RepairChildConstraints,
    RetireChild,
    ReviseWork,
    Transition,
)
from tars.agentic.objective.objective_work_view import ObjectiveContractError


def prepare_primary_update(update, tree, source, state, *, trusted_operation=None):
    trusted_operation = trusted_operation or next((
        receipt.operation for receipt in tree.history if receipt.operation.source == source
    ), None)
    latest = next(reversed(tree.interpretations.values()), None)
    if (latest is None or latest.source.turn_id != source.turn_id
            or latest.status != "applied"):
        raise ObjectiveRuntimeError("invalid_operation", "planning must follow the current user")
    if trusted_operation is not None:
        from tars.agentic.primary.primary_update_recovery import recover_primary_update

        return recover_primary_update(update, tree, source, state, trusted_operation)
    from tars.agentic.primary.primary_contract_update import prepare_contract_update

    operation, context = prepare_contract_update(
        update, tree, source, state, _prepare_primary_plan,
    )
    return operation, context


def _prepare_primary_plan(update, tree, source, state, *, focus_hint=None, repairs_verified=False):
    from tars.agentic.primary.primary_turn_scope import primary_scope_receipt
    from tars.turn_steering import current_quote_matches

    actions = update.actions
    scope = state["_primary_turn_scope"]
    option = scope.get("question_option") or {}
    relationship = scope.get("selected_scope") or option.get("scope")
    step_selection = relationship == "continuation" or (
        relationship is None and (scope.get("request_source_kind") == "selected_proposal" or bool(option))
    )
    for action in actions:
        if step_selection and isinstance(action, (CreateRoot, ReconcileRoot)):
            from tars.source_quotes import source_quote
            from tars.turn_steering import steering_messages

            quote = action.outcome if isinstance(action, CreateRoot) else action.source_quote
            if not any(source_quote(message["content"], quote) is not None
                       for message in steering_messages(state, source.turn_id)):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "a selected step does not replace the delivery goal. Revise the child, "
                    "or quote newer direct user steering in source_quote (in outcome for a new root).",
                )
        if (scope.get("request_source_kind") == "selected_proposal" and relationship == "correction"
                and isinstance(action, ReconcileRoot) and not action.source_quote):
            raise ObjectiveRuntimeError(
                "invalid_operation", "quote the selected correction or newer user instruction when revising the root",
            )
        if isinstance(action, (ReconcileRoot, RetireChild)):
            if action.source_quote is not None and not current_quote_matches(
                state, action.source_quote, source.turn_id,
            ):
                raise ObjectiveRuntimeError("invalid_operation", "planning quote/source mismatched")
            if not (action.source_quote or action.reason and action.reason.strip()):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "explain the planning correction or cite the current user",
                )
    selections = [
        action if isinstance(action, Focus) else Focus(
            kind="change_focus", root_id=tree.focused_root_id, active_node_id=action.node_id,
        )
        for action in actions
        if isinstance(action, Focus) or isinstance(action, Transition) and action.status == "active"
    ]
    if len(selections) > 1:
        raise ObjectiveRuntimeError(
            "invalid_operation", "select one final focus per update",
        )
    for action in actions:
        if isinstance(action, ReviseWork):
            node = tree.nodes.get(action.node_id)
            if node is None or node.status in {"completed", "cancelled", "superseded"}:
                raise ObjectiveRuntimeError(
                    "invalid_operation", "refine unfinished work only",
                )
            if node.parent_id is None:
                from tars.agentic.primary.primary_auto_completion import only_answers_can_deliver
                from tars.runtime_context import turn_scratch

                answer = turn_scratch(state).get("_terminal_answer_evidence")
                current = {criterion.id: criterion for criterion in node.criteria}
                revised = {criterion.id: criterion for criterion in action.criteria}
                answer_retype = (
                    isinstance(answer, dict)
                    and answer.get("turn_uid") == source.turn_id
                    and (node.source.turn_id == source.turn_id or only_answers_can_deliver(node, state))
                    and action.outcome == node.outcome
                    and current.keys() == revised.keys()
                    and any(current[key].evidence_kind != revised[key].evidence_kind
                            for key in current)
                    and all(
                        current[key].description == revised[key].description
                        and (
                            current[key].evidence_kind == revised[key].evidence_kind
                            or (current[key].evidence_kind == "observation"
                                and revised[key].evidence_kind == "answer")
                        )
                        for key in current
                    )
                )
                if not answer_retype:
                    raise ObjectiveContractError(
                        "invalid_operation",
                        "reconcile changes to an existing goal; only a root from this turn, or "
                        "one no work was done for, may bind terminal answer evidence",
                        issue="root_revision_requires_reconciliation", root_id=node.id,
                        root_turn_uid=node.source.turn_id, current_turn_uid=source.turn_id,
                        expected_criterion_ids=sorted(current), received_criterion_ids=sorted(revised),
                        required_action="reconcile_root", required_fields=["root_id", "reason or source_quote"],
                    )
    retirements = [action for action in actions if isinstance(action, RetireChild)]
    retired = set()
    if retirements:
        for action in retirements:
            node = tree.nodes.get(action.node_id)
            if (node is None
                    or node.parent_id is None or node.id in retired
                    or node.status not in {"pending", "active", "blocked"}):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "retire each unfinished child once",
                )
            retired.add(node.id)
    reconciles = [action for action in actions if isinstance(action, ReconcileRoot)]
    if reconciles:
        if len(reconciles) != 1 or actions[0] is not reconciles[0]:
            raise ObjectiveRuntimeError("invalid_operation", "reconcile the root first")
        action = reconciles[0]
        root = tree.nodes.get(action.root_id)
        if (root is None or root.id != tree.focused_root_id or root.parent_id is not None
                or root.status in {"completed", "cancelled", "superseded"}):
            raise ObjectiveRuntimeError("invalid_operation", "root decision lacks user provenance")
    successor = any(isinstance(action, CreateRoot) for action in actions)
    root_constraints = {}
    root = tree.nodes.get(tree.focused_root_id)
    constraints = list(root.constraints) if successor and root is not None else []
    records = scope.get("constraint_records")
    retained_settled = (
        scope.get("retained_settled_root") and root is not None
        and root.status in {"completed", "cancelled", "superseded"}
    )
    successor_ids = (scope.get("successor_constraint_ids") or ()) if retained_settled else ()
    changed_focus = next((action for action in selections
                          if action.active_node_id != tree.active_node_id), None)
    if records is not None and changed_focus is not None:
        from tars.agentic.primary.primary_constraints import constraints_for_work

        records = constraints_for_work(tree, records, changed_focus.active_node_id)
    if successor and records is not None:
        from tars.agentic.primary.primary_constraints import (
            constraint_record_id,
            successor_local_records,
            work_constraint_records,
        )
        from tars.agentic.primary.primary_request_provenance import instruction_source_kind

        local_records = successor_local_records(records, successor_ids)
        records = [record for record in records if record["scope"] == "session"]
        records.extend(record for record in local_records if record["scope"] == "objective")
        constraints = list(dict.fromkeys(record["quote"] for record in records))
        owned_work = work_constraint_records(tree)
        for action in actions:
            if isinstance(action, CreateRoot):
                root_constraints[action.id] = []
                work_owner = (
                    (focus_hint.active_node_id if focus_hint is not None else None) or action.id
                )
                for record in local_records:
                    if record["scope"] != "turn":
                        continue
                    records.append({
                        **record,
                        "id": constraint_record_id(
                            record["source_id"], record["quote"], owned_work,
                            work_node_id=work_owner,
                        ),
                        "work_node_id": work_owner,
                    })
                for text in action.constraints:
                    from tars.turn_steering import current_user_records

                    user = next((entry for entry in current_user_records(state, source.turn_id)
                                 if text and text in entry.get("content", "")), None)
                    if user is None:
                        raise ObjectiveRuntimeError(
                            "invalid_operation", "root restrictions must quote the user source",
                        )
                    source_id = f"user-request:{user['turn_uid']}"
                    source_kind = instruction_source_kind(tree, state, user["turn_uid"])
                    local = source_kind != "user_request"
                    work_node_id = work_owner if local else None
                    record_id = constraint_record_id(
                        source_id, text, owned_work, work_node_id=work_node_id,
                    )
                    if any(
                        record["id"] == record_id
                        or (record["source_id"] == source_id and record["quote"] == text
                            and record.get("work_node_id") == work_owner)
                        for record in records
                    ):
                        continue
                    if not local:
                        root_constraints[action.id].append(text)
                    records.append({
                        "id": record_id,
                        "source_id": source_id, "quote": text,
                        "scope": "turn" if local else "objective",
                        "source_turn_uid": user["turn_uid"], "source_kind": source_kind,
                        **({"work_node_id": work_node_id} if local else {}),
                    })
    repairs = [action for action in actions if isinstance(action, RepairChildConstraints)]
    current_constraints = list(dict.fromkeys(
        [record["quote"] for record in records] if records is not None
        else (scope.get("response_constraints") or [])
    ))
    if repairs and any(
        not set(action.constraints).issubset(current_constraints) for action in repairs
    ):
        raise ObjectiveRuntimeError(
            "invalid_operation", "declare source restrictions before changing their text",
        )
    completions, observations, checks = {}, {}, set()
    revised_criteria = {}
    completing = {action.node_id for action in actions if isinstance(action, CompleteNode)}
    settling = completing | retired | {
        action.node_id for action in actions
        if isinstance(action, Transition) and action.status == "blocked"
    }
    has_replacement = any(selection.active_node_id is not None for selection in selections)
    if (not successor and tree.active_node_id is not None
            and tree.active_node_id not in settling
            and any(selection.active_node_id is None for selection in selections)):
        raise ObjectiveRuntimeError(
            "invalid_operation", "settle the selected work or select its replacement before clearing focus",
        )
    for action in actions:
        if isinstance(action, ReviseWork):
            revised_criteria[action.node_id] = action.criteria
        elif isinstance(action, ReconcileRoot) and action.criteria is not None:
            revised_criteria[action.root_id] = action.criteria
        if isinstance(action, CompleteNode):
            from tars.agentic.primary.primary_work_completion import completion_evidence

            if action.node_id in completions:
                raise ObjectiveRuntimeError("invalid_operation", "complete each node once")
            completed, observed, accepted = completion_evidence(
                action, tree, state, completing_node_ids=completing,
                criteria=revised_criteria.get(action.node_id),
            )
            completions[action.node_id] = completed
            observations.update(observed)
            checks.update(accepted)
    normalized_actions = []
    for action in actions:
        if isinstance(action, Transition) and action.status == "active":
            action = selections[0]
        elif isinstance(action, CreateRoot) and action.id in root_constraints:
            action = action.model_copy(update={"constraints": root_constraints[action.id]})
        normalized_actions.append(action)
    normalized = update.model_copy(update={"actions": normalized_actions})
    operation = normalized.operation(
        tree.session_id, source, tree=tree, repair_recovery=True,
        successor_verified=successor, successor_constraints=constraints,
        retained_node_ids=frozenset(tree.nodes),
        completion=completions or None, repairs_verified=repairs_verified,
    )
    if successor and not selections:
        from tars.agentic.objective.objective_state import ChangeFocus, ChangeSet

        operation = operation.model_copy(update={"action": ChangeSet(actions=[
            *operation.action.actions,
            ChangeFocus(root_id=next(action.id for action in actions if isinstance(action, CreateRoot))),
        ])})
    metadata = {
        **(operation.intake_transition or {}),
        "primary_scope_update": True, "primary_update": update.model_dump(),
        "root_id": next((action.id for action in actions if isinstance(action, CreateRoot)),
                        tree.focused_root_id),
    }
    metadata["constraint_records"] = records
    metadata["constraints_selected"] = scope.get("constraints_selected", False)
    metadata["successor_constraint_ids"] = [] if successor else list(successor_ids)
    metadata["response_constraints"] = current_constraints
    if tree.active_node_id is not None and tree.active_node_id in settling and not has_replacement:
        metadata["settled_work_node_id"] = tree.active_node_id
    if observations:
        metadata["primary_completion_observations"] = observations
        metadata["completion_judgment_source"] = "primary_agent"
    if successor and records is not None:
        metadata["response_constraints"] = list(dict.fromkeys(
            record["quote"] for record in records
        ))
    previous = next((receipt.operation for receipt in reversed(tree.history)
                     if receipt.operation.source.turn_id == source.turn_id
                     and (receipt.operation.intake_transition or {}).get("primary_scope_update")
                     is True), None)
    if previous is None:
        receipt = primary_scope_receipt(tree, source.turn_id)
        previous = receipt.operation if receipt is not None else None
    metadata["prior_scope_id"] = previous.id if previous is not None else None
    metadata["prior_instructions"] = [{
        "id": f"user-request:{source.turn_id}", "source_turn_uid": source.turn_id,
        "scope": "conversation",
    }]
    if repairs:
        metadata["response_constraints"] = current_constraints
        from hashlib import sha256

        metadata["prior_instructions"].extend({
            "id": "instruction:" + sha256(text.encode()).hexdigest(),
            "text": text, "source_turn_uid": source.turn_id, "scope": "turn",
        } for text in metadata["response_constraints"])
    operation = operation.model_copy(update={"intake_transition": metadata})
    return operation, ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset({source.turn_id}),
        known_evidence_ids=frozenset(observations), accepted_checks=frozenset(checks),
    )
