"""Trusted evidence verification and deterministic completion reconstruction."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_acceptance_store import AcceptanceRecord
from tars.agentic.objective.objective_local_constraints import pending_local_scope
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import AttachEvidence, TransitionNode

VERIFIER = "read-output-sha256:v1"
SEMANTIC_VERIFIER = "cited-observation:v1"
ROLLUP_VERIFIER = "completed-children:v1"
PREFIX = "Read output SHA256 equals "


def digest_criterion(criterion):
    description = criterion.description
    return (description.startswith(PREFIX)
            and len(description[len(PREFIX):]) == 64
            and all(ch in "0123456789abcdef" for ch in description[len(PREFIX):]))


def supported(node, local_scope=()):
    return bool(node.criteria) and set(node.constraints).issubset(local_scope or ())


def verified_constraint_scope(tree):
    return set(pending_local_scope(tree, tree.focused_root_id) or ()) | set(
        tree.nodes[tree.focused_root_id].constraints
    )


def _missing_scope(node, local_scope):
    return sorted(set(node.constraints) - local_scope)


def check_scope(tree, node):
    if tree.active_node_id != node.id or node.status != "active":
        raise ObjectiveRuntimeError("invalid_acceptance", "completion needs the active node")
    local_scope = verified_constraint_scope(tree)
    ancestor = node
    while ancestor.parent_id is not None:
        ancestor = tree.nodes[ancestor.parent_id]
        if not set(ancestor.constraints).issubset(local_scope or ()) or ancestor.status in {
            "blocked", "completed", "cancelled", "superseded",
        }:
            raise ObjectiveRuntimeError("invalid_acceptance", "ancestor blocks completion")
    if ancestor.id != tree.focused_root_id or not supported(node, local_scope):
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "completion scope is not verified; missing local "
            f"constraints: {json.dumps(_missing_scope(node, local_scope), ensure_ascii=False)}",
        )
    for child in tree.nodes.values():
        parent = child.parent_id
        while parent is not None:
            if (parent == node.id and child.required
                    and child.status not in {"completed", "superseded"}):
                raise ObjectiveRuntimeError("unfinished_children", "required descendant unfinished")
            parent = tree.nodes[parent].parent_id


def record_acceptances(state, results, *, tree=None):
    if state.get("_objective_delegation") is not None:
        return
    from tars.agentic.objective.objective_result_fence import require_origin
    from tars.agentic.objective.objective_storage import storage_for_state

    storage = storage_for_state(state)
    if storage is None or storage.acceptances is None:
        return
    for result in results:
        if result.get("objective_stale"):
            continue
        origin = (state.get("_objective_result_origins") or {}).get(result["tool_call_id"])
        if not origin or origin.get("name") != "Read":
            continue
        content = str(result.get("content") or "")
        if not content or content.startswith(
            ("ERROR:", "BLOCKED:", "TIMEOUT:", "CACHED", "DUPLICATE"),
        ):
            continue
        tree = require_origin(state, origin, tree=tree)
        node = tree.nodes.get(tree.active_node_id)
        local_scope = verified_constraint_scope(tree)
        if node is None or node.status != "active" or not supported(node, local_scope):
            continue
        output_hash = sha256(content.encode()).hexdigest()
        records = []
        for criterion in node.criteria:
            if not digest_criterion(criterion) or criterion.description != PREFIX + output_hash:
                continue
            record = AcceptanceRecord(
                session_id=tree.session_id, revision=tree.revision,
                root_id=tree.focused_root_id, node=node, evidence_origin=origin,
                artifact_sha256=output_hash, artifact_content=content,
                verifier=VERIFIER, criterion_id=criterion.id,
            )
            records.append(storage.acceptances.put(record))
            from tars.agentic.turn.turn_outcome import record_execution_event

            record_execution_event(
                state, "artifact_verified", evidence_id=records[-1],
                node_id=node.id, criterion_id=criterion.id, call_id=result["tool_call_id"],
            )
        if records:
            result["acceptance_record_ids"] = records
            # Tool content makes server-generated references available to the next model call.
            result["content"] = content + "\nAcceptance record IDs: " + ", ".join(records)


def completion_actions(update, storage, tree, source, state=None, *, record_ids=None):
    """Rebuild verified evidence and durable user attestation before completion."""
    action = update.actions[0]
    from tars.agentic.objective.objective_tool_contract import CompleteFromChildren, CompleteNode

    rollup = isinstance(action, CompleteFromChildren)
    if len(update.actions) != 1 or not isinstance(action, (CompleteNode, CompleteFromChildren)):
        raise ObjectiveRuntimeError("invalid_acceptance", "completion must be the sole action")
    if storage.acceptances is None:
        raise ObjectiveRuntimeError("invalid_acceptance", "durable acceptance store unavailable")
    if rollup and record_ids is None:
        raise ObjectiveRuntimeError("invalid_acceptance", "parent acceptance is unavailable")
    records = []
    for record_id in record_ids if rollup else action.acceptance_record_ids:
        record = storage.acceptances.load(tree.session_id, record_id)
        if record is None or record.id != record_id:
            raise ObjectiveRuntimeError(
                "invalid_acceptance", "acceptance record missing or changed",
            )
        records.append(record)
    if not records:
        raise ObjectiveRuntimeError("invalid_acceptance", "acceptance records required")
    node = records[0].node
    if not rollup and node.id != action.node_id and node.id in tree.nodes:
        raise ObjectiveRuntimeError(
            "invalid_acceptance", "a child acceptance cannot directly complete its parent; "
            "use complete_from_children when all required children are completed",
        )
    evidence = {}
    for record in records:
        origin = record.evidence_origin
        criterion = next((c for c in node.criteria if c.id == record.criterion_id), None)
        if (
            record.session_id != tree.session_id or record.revision != update.expected_revision
            or record.node != node or node.id != action.node_id
            or record.root_id != records[0].root_id
            or criterion is None
            or (record.verifier == VERIFIER and (
                not digest_criterion(criterion)
                or criterion.description != PREFIX + record.artifact_sha256))
            or (record.verifier == SEMANTIC_VERIFIER
                and criterion.description.startswith(PREFIX))
            or (record.verifier == ROLLUP_VERIFIER) != rollup
            or record.verifier not in {VERIFIER, SEMANTIC_VERIFIER, ROLLUP_VERIFIER}
            or sha256(record.artifact_content.encode()).hexdigest() != record.artifact_sha256
            or origin.get("session_id") != tree.session_id
            or origin.get("revision") != record.revision
            or origin.get("name") not in (
                {"CompletedChildren"} if rollup else
                {"Read", "Shell"} if record.verifier == SEMANTIC_VERIFIER else {"Read"}
            )
            or not origin.get("call_id") or origin.get("turn_id") != source.turn_id
            or (rollup and origin.get("call_id") != source.call_id)
        ):
            raise ObjectiveRuntimeError("invalid_acceptance", "acceptance scope/origin mismatch")
        if origin["name"] in {"Read", "Shell"}:
            from tars.agentic.objective.objective_evidence_tool import checkpointed_evidence_is_current

            if state is None or not checkpointed_evidence_is_current(
                state, origin["call_id"], origin["name"],
            ):
                raise ObjectiveRuntimeError(
                    "revision_conflict", "evidence changed after the verified observation",
                )
        evidence.setdefault(record.criterion_id, []).append("acceptance:" + record.id)
    local_scope = verified_constraint_scope(tree)
    missing = {criterion.id for criterion in node.criteria} - set(evidence)
    if missing:
        raise ObjectiveRuntimeError(
            "invalid_acceptance", f"missing criterion acceptance: {', '.join(sorted(missing))}",
        )
    if not supported(node, local_scope):
        missing_scope = _missing_scope(node, local_scope)
        raise ObjectiveRuntimeError(
            "unsupported_criteria", "completion constraints are not in verified local scope: "
            f"{json.dumps(missing_scope, ensure_ascii=False)}. Reconcile the selected step "
            "with the verified root scope without dropping user restrictions",
        )
    actions = [
        AttachEvidence(node_id=node.id, evidence_id=eid)
        for ids in evidence.values() for eid in ids if eid not in node.evidence_ids
    ]
    actions.append(TransitionNode(
        node_id=node.id, status="completed", reason=action.reason, completion_evidence=evidence,
    ))
    context = ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        known_evidence_ids=frozenset(eid for ids in evidence.values() for eid in ids),
        accepted_checks=frozenset(
            (node.id, cid, eid) for cid, ids in evidence.items() for eid in ids
        ),
    )
    return actions, context, node, records[0].root_id


def prepare_update(
    update, storage, tree, source, state=None, *, repair_recovery=False,
    trusted_operation=None, answer_only=False,
):
    from tars.agentic.objective.objective_tool_contract import (
        CompleteFromChildren,
        CompleteNode,
        CreateRoot,
        ReconcileRoot,
        RefreshDeliverySha,
        RetireChild,
        TreeUpdate,
    )
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if (primary_scope_for_state(state or {})
            and any(isinstance(action, CompleteNode) and action.evidence_by_criterion
                    for action in update.actions)):
        from tars.agentic.primary.primary_tree_update import prepare_primary_update

        return prepare_primary_update(
            update, tree, source, state, trusted_operation=trusted_operation,
        )

    if not any(isinstance(a, (CompleteNode, CompleteFromChildren)) for a in update.actions):
        from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
        if primary_scope_for_state(state or {}) and not any(
            isinstance(action, RefreshDeliverySha) for action in update.actions
        ):
            from tars.agentic.primary.primary_tree_update import prepare_primary_update

            return prepare_primary_update(
                update, tree, source, state, trusted_operation=trusted_operation,
            )
        from tars.agentic.objective.objective_active_scope_repair import prepare_active_scope_repair
        from tars.agentic.objective.objective_tool_contract import ReviseWork

        if any(isinstance(action, ReviseWork) for action in update.actions):
            raise ObjectiveRuntimeError(
                "invalid_operation", "work refinement requires primary-agent admission",
            )

        active_repair = prepare_active_scope_repair(
            update, tree, source, state or {}, trusted_operation=trusted_operation,
        )
        if active_repair is not None:
            return active_repair
        retirements = [action for action in update.actions if isinstance(action, RetireChild)]
        if retirements:
            if len(retirements) != len(update.actions):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "retirements cannot be mixed with other changes",
                )
            prior = trusted_operation or next(
                (receipt.operation for receipt in tree.history
                 if receipt.operation.source == source), None,
            )
            if prior is not None:
                if TreeUpdate.model_validate(
                    (prior.intake_transition or {}).get("retire_node"),
                ) != update:
                    raise ObjectiveRuntimeError(
                        "invalid_operation", "retirement call changed",
                    )
                return prior, ValidationContext(
                    source_turn_id=source.turn_id, source_call_id=source.call_id,
                    authorized_user_turn_ids=frozenset({source.turn_id}),
                )
            raise ObjectiveRuntimeError(
                "invalid_operation", "work retirement requires primary-agent admission",
            )
        reconciles = [action for action in update.actions
                      if isinstance(action, ReconcileRoot)]
        if reconciles:
            action = reconciles[0]
            if (len(reconciles) != 1 or update.actions[0] is not action
                    or len(update.actions) > 2
                    or (len(update.actions) == 2 and not (
                        update.actions[1].kind == "change_focus"
                        and update.actions[1].root_id == action.root_id
                        and update.actions[1].active_node_id is None
                    ))):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "reconcile the root alone or clear its old focus; "
                    "for new work under the existing goal, create and focus a child instead",
                )
            prior = trusted_operation or next(
                (receipt.operation for receipt in tree.history
                 if receipt.operation.source == source), None,
            )
            if prior is not None:
                if TreeUpdate.model_validate(
                    (prior.intake_transition or {}).get("root_reconciliation"),
                ) != update:
                    raise ObjectiveRuntimeError(
                        "invalid_operation", "root reconciliation call changed",
                    )
                return prior, ValidationContext(
                    source_turn_id=source.turn_id, source_call_id=source.call_id,
                    authorized_user_turn_ids=frozenset({source.turn_id}),
                )
            raise ObjectiveRuntimeError(
                "invalid_operation", "root reconciliation requires primary-agent admission",
            )
        refreshes = [action for action in update.actions
                     if isinstance(action, RefreshDeliverySha)]
        if refreshes:
            if len(update.actions) != 1:
                raise ObjectiveRuntimeError(
                    "invalid_operation", "delivery SHA refresh must stand alone",
                )
            prior = trusted_operation or next(
                (receipt.operation for receipt in tree.history
                 if receipt.operation.source == source), None,
            )
            if prior is not None:
                if (prior.intake_transition or {}).get(
                    "delivery_refresh",
                ) != refreshes[0].model_dump():
                    raise ObjectiveRuntimeError(
                        "invalid_operation", "delivery refresh call changed",
                    )
                return prior, ValidationContext(
                    source_turn_id=source.turn_id, source_call_id=source.call_id,
                    authorized_user_turn_ids=frozenset({source.turn_id}),
                )
            from tars.agentic.objective.objective_delivery_criteria import verify_delivery_sha_refresh

            verify_delivery_sha_refresh(refreshes[0], tree, state or {})
        successor = any(isinstance(action, CreateRoot) for action in update.actions)
        retained = []
        if successor:
            intake = next((receipt.operation.intake_transition
                           for receipt in reversed(tree.history)
                           if receipt.operation.source.turn_id == source.turn_id
                           and receipt.operation.source.call_id is None
                           and receipt.operation.intake_transition is not None), None)
            if answer_only or intake is not None and intake.get("answer_only") is True:
                raise ObjectiveRuntimeError(
                    "restricted_tool", "answer-only work cannot create an objective",
                )
            latest = next(reversed(tree.interpretations.values()), None)
            if (latest is None or latest.source.turn_id != source.turn_id
                    or latest.status != "applied"):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "successor objective must follow the latest user request",
                )
            prior = trusted_operation or next((receipt.operation for receipt in tree.history
                                               if receipt.operation.source == source), None)
            if prior is None:
                raise ObjectiveRuntimeError(
                    "invalid_operation", "a successor objective requires primary-agent admission",
                )
            transition = prior.intake_transition or {}
            retained = transition.get("successor_retained_constraints")
            if (transition.get("tool_root_verified") is not True
                    or not isinstance(retained, list)
                    or any(not isinstance(text, str) for text in retained)):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "successor checkpoint lacks verification",
                )
            if (tree.revision == update.expected_revision
                    and not set(retained).issubset(
                        tree.nodes[tree.focused_root_id].constraints
                    )):
                raise ObjectiveRuntimeError(
                    "invalid_operation", "successor restrictions changed after verification",
                )
        return update.operation(
            tree.session_id, source, tree=tree, repair_recovery=repair_recovery,
            successor_verified=successor, successor_constraints=retained,
        ), ValidationContext(
            source_turn_id=source.turn_id, source_call_id=source.call_id,
            authorized_user_turn_ids=(
                frozenset({source.turn_id})
                if successor or any(
                    action.kind in {"repair_child_constraints", "refresh_delivery_sha",
                                    "reconcile_root"}
                    for action in update.actions
                )
                else frozenset()
            ),
        )
    rollup = isinstance(update.actions[0], CompleteFromChildren)
    if rollup:
        from tars.agentic.objective.objective_rollup import check_rollup_scope, rollup_record_ids

        record_ids = rollup_record_ids(update, storage, tree, source, state,
                                       trusted_operation=trusted_operation)
    else:
        record_ids = None
    actions, context, node, root_id = completion_actions(
        update, storage, tree, source, state, record_ids=record_ids,
    )
    operation = update.operation(tree.session_id, source, completion=actions)
    prior = next((r for r in tree.history if r.operation.id == operation.id), None)
    if prior is None:
        if tree.revision != update.expected_revision or tree.nodes.get(node.id) != node:
            raise ObjectiveRuntimeError("revision_conflict", "completion scope changed")
        (check_rollup_scope if rollup else check_scope)(tree, node)
        if tree.focused_root_id != root_id:
            raise ObjectiveRuntimeError("revision_conflict", "completion root changed")
    elif prior.operation != operation:
        raise ObjectiveRuntimeError("invalid_acceptance", "completion call reused with changes")
    return operation, context
