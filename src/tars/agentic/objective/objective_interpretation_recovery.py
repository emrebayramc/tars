"""Recover and validate a checkpointed legacy objective intake.

Legacy (pre-primary) intake no longer classifies new turns. This module only
replays the deterministic translation of an operation that was already
prepared, so a stored checkpoint can settle after an upgrade.
"""
from __future__ import annotations

from hashlib import sha256

from tars.agentic.objective.objective_history import _objective_source_verified, _resume_candidates
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    Criterion,
    Node,
    ResolveInterpretation,
    ResolveNewObjective,
    TransitionNode,
)

_RESUME_BLOCKED_REASON = "User requested continuation of the blocked objective"


def interpretation_action(tree, item, transition, *, source_verified=False,
                          semantic_verified=False, compatible_node_ids=frozenset(),
                          pending_resolved=False, local_step_verified=False,
                          corrected_prior_ids=None):
    """Conservative translation: a scope rewrite needs structured node changes."""
    replacement = (
        transition.intent in {"new_task", "scope_change"}
        and transition.objective_update == "replace"
    )
    bootstrap_correction = (
        transition.intent == "correction" and transition.objective_update == "preserve_main"
        and not tree.nodes
    )
    superseded = [
        prior.id for prior in tree.interpretations.values()
        if prior.id != item.id and prior.status == "needs_clarification"
    ]
    if corrected_prior_ids is not None:
        superseded = corrected_prior_ids
    previous_root = tree.nodes.get(tree.focused_root_id)
    if (replacement and previous_root is not None and not transition.answer_only
            and source_verified and transition.proposed_main_objective.strip()):
        return ResolveInterpretation(
            interpretation_id=item.id, resolution="continuation",
        )
    if replacement or bootstrap_correction or (
        transition.intent == "continuation" and transition.objective_update == "preserve_main"
        and not tree.nodes
        and transition.proposed_main_objective
    ):
        outcome = (
            transition.reconciled_main_objective if bootstrap_correction
            else transition.proposed_main_objective
        )
        if not outcome.strip() or not source_verified or not semantic_verified:
            return ResolveInterpretation(
                interpretation_id=item.id, resolution="needs_clarification",
                error_ref="No grounded objective could be recovered from the user request",
            )
        root_id = f"root:{sha256(item.id.encode()).hexdigest()}"
        return ChangeSet(actions=[
            ResolveNewObjective(
                interpretation_id=item.id,
                superseded_interpretation_ids=superseded,
                root=Node(
                    id=root_id, outcome=outcome, source=item.source,
                    criteria=[Criterion(id="request", description=outcome)],
                    constraints=[text for text in transition.response_constraints if text.strip()],
                ),
            ),
            ChangeFocus(root_id=root_id, active_node_id=None),
        ])
    if (transition.answer_only and transition.objective_update == "preserve_main"
            and tree.focused_root_id in tree.nodes):
        return ResolveInterpretation(
            interpretation_id=item.id, resolution="continuation",
            superseded_interpretation_ids=superseded if pending_resolved else [],
        )
    if transition.intent == "continuation" and transition.objective_update == "preserve_main":
        root = tree.nodes.get(tree.focused_root_id)
        if (superseded and not semantic_verified and not transition.answer_only
                and root is not None
                and root.status not in {"completed", "cancelled", "superseded"}):
            return ResolveInterpretation(
                interpretation_id=item.id, resolution="needs_clarification",
                error_ref="The pending request could not be reconciled with this continuation",
            )
        if not tree.nodes:
            return ResolveInterpretation(
                interpretation_id=item.id, resolution="needs_clarification",
                error_ref="No unfinished user request could be recovered from history",
            )
        if local_step_verified and root is not None:
            scope = transition.scope.strip()
            if not scope:
                return ResolveInterpretation(
                    interpretation_id=item.id, resolution="needs_clarification",
                    error_ref="No concrete local step was established from the request",
                )
            step_id = f"step:{sha256(item.id.encode()).hexdigest()}"
            actions = [ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
                superseded_interpretation_ids=superseded if pending_resolved else [],
            )]
            if root.status == "blocked":
                actions.append(TransitionNode(
                    node_id=root.id, status="pending", reason=_RESUME_BLOCKED_REASON,
                ))
            actions.extend([
                CreateNode(node=Node(
                    id=step_id, parent_id=root.id, outcome=scope, source=item.source,
                    criteria=[Criterion(id="request", description=scope)],
                    constraints=list(transition.response_constraints),
                )),
                ChangeFocus(root_id=root.id, active_node_id=step_id),
            ])
            return ChangeSet(actions=actions)
        if tree.active_node_id is None and root is not None and root.status == "blocked":
            return ChangeSet(actions=[
                ResolveInterpretation(
                    interpretation_id=item.id, resolution="continuation",
                    superseded_interpretation_ids=superseded if pending_resolved else [],
                ),
                TransitionNode(node_id=root.id, status="pending", reason=_RESUME_BLOCKED_REASON),
                TransitionNode(node_id=root.id, status="active", reason=_RESUME_BLOCKED_REASON),
            ])
        return ResolveInterpretation(
            interpretation_id=item.id, resolution="continuation",
            superseded_interpretation_ids=superseded if pending_resolved else [],
        )
    root = tree.nodes.get(tree.focused_root_id)
    constraints = [text for text in transition.response_constraints if text.strip()]
    reconciled = transition.reconciled_main_objective if (
        source_verified and semantic_verified
    ) else ""
    if (transition.intent == "correction" and transition.objective_update == "preserve_main"
            and semantic_verified
            and (not transition.reconciled_main_objective or reconciled)
            and root is not None and (
                reconciled or constraints or transition.superseded_constraints
                or transition.superseded_constraint_refs
            )):
        from tars.agentic.objective.objective_correction_actions import verified_correction_action

        return verified_correction_action(
            tree, root, item, transition, superseded,
            reconciled or root.outcome, compatible_node_ids,
        )
    return ResolveInterpretation(
        interpretation_id=item.id, resolution="needs_clarification",
        error_ref=transition.rationale.strip() or "structured interpretation required",
    )


def interpretation_recovery_context(state, tree, operation):
    """Rebuild user authorization only for the bounded semantic intake contract."""
    if (operation.intake_transition or {}).get("primary_turn") is True:
        from tars.agentic.primary.primary_turn_scope import primary_recovery_context

        return primary_recovery_context(state, tree, operation)
    turn_id = operation.source.turn_id
    items = [item for item in tree.interpretations.values() if item.source.turn_id == turn_id]
    records = [
        entry for entry in state.get("history", [])
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    if (
        operation.source.call_id is not None or len(items) != 1 or len(records) != 1
        or records[0].get("content") != items[0].user_text
    ):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "original semantic turn record mismatched",
        )
    item = items[0]
    action = operation.action
    intake = operation.intake_transition or {}
    if (intake.get("local_step_verified") is True
            and intake.get("partially_superseded_constraints")
            and isinstance(action, ChangeSet)
            and any(isinstance(part, ChangeFocus) and part.active_node_id is not None
                    for part in action.actions)
            and intake.get("partial_focus_authorized") is not True
            and not any(receipt.operation == operation for receipt in tree.history)):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "partial local focus was not authorized before preparation",
        )
    supported = False
    if (operation.intake_transition or {}).get("selected_next_action_source"):
        from tars.agentic.objective.objective_selected_action import selected_action_operation
        from tars.server.selected_next_action import parse_selected_action, validate_selected_next_action

        source_uid = operation.intake_transition["selected_next_action_source"]
        source = (records[0].get("extras") or {}).get("selected_next_action_source")
        selected_uid, selected_scope = parse_selected_action(source)
        validate_selected_next_action(state, source_uid, item.user_text, current_turn_uid=turn_id,
                                      selected_scope=selected_scope)
        if (selected_uid == source_uid and selected_scope == "continuation"
                and operation.intake_transition.get("selected_next_action_scope") == selected_scope):
            if any(receipt.operation == operation for receipt in tree.history):
                supported = True
            else:
                selected = selected_action_operation(state, tree, item, turn_id)
                if selected is not None and intake.get("partial_focus_authorized") is True:
                    expected = selected[0]
                    selected = (expected.model_copy(update={
                        "intake_transition": {
                            **expected.intake_transition, "partial_focus_authorized": True,
                        },
                    }), selected[1])
                supported = selected is not None and selected[0] == operation
    elif operation.intake_transition is not None:
        from tars.agentic.objective.conversation_transition import ConversationTransitionOut

        selected_scope = operation.intake_transition.get("selected_action_scope")
        if selected_scope is not None:
            from tars.agentic.objective.objective_selected_action import selected_action_choice

            choice = selected_action_choice(state, item, turn_id)
            if choice is None or choice[1] != selected_scope:
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "selected action record mismatched",
                )
        transition = ConversationTransitionOut.model_validate(operation.intake_transition)
        if any(receipt.operation == operation for receipt in tree.history):
            supported = True
        else:
            supported = action == interpretation_action(
                tree, item, transition,
                source_verified=_objective_source_verified(state, item, transition, tree),
                semantic_verified=operation.intake_transition.get("semantic_verified") is True,
                compatible_node_ids=frozenset(
                    operation.intake_transition.get("compatible_node_ids") or []
                ),
                pending_resolved=operation.intake_transition.get("pending_resolved") is True,
                local_step_verified=operation.intake_transition.get("local_step_verified") is True,
                corrected_prior_ids=operation.intake_transition.get("corrected_prior_ids"),
            )
            root = tree.nodes.get(tree.focused_root_id)
            if (not supported and root is not None and root.status == "blocked"
                    and operation.intake_transition.get("local_step_verified") is True
                    and len(transition.partially_superseded_constraints) == len(
                        set(transition.partially_superseded_constraints)
                    )
                    and set(transition.partially_superseded_constraints).issubset(
                        transition.response_constraints
                    )
                    and transition.intent == "continuation"
                    and transition.objective_update == "preserve_main"
                    and not transition.answer_only):
                prior_ids = operation.intake_transition.get("corrected_prior_ids")
                if prior_ids is None:
                    prior_ids = [
                        prior.id for prior in tree.interpretations.values()
                        if prior.id != item.id and prior.status == "needs_clarification"
                    ]
                supported = action == ResolveInterpretation(
                    interpretation_id=item.id, resolution="continuation",
                    superseded_interpretation_ids=(
                        prior_ids if operation.intake_transition.get("pending_resolved") is True
                        else []
                    ),
                )
    elif isinstance(action, ResolveInterpretation):
        supported = action.interpretation_id == item.id and not action.changes
        if action.resolution == "correction":
            root = tree.nodes.get(tree.focused_root_id)
            revision = action.revision
            supported = supported and root is not None and revision is not None and (
                revision.node_id == root.id and revision.outcome == root.outcome
                and revision.criteria == root.criteria
                and set(root.constraints).issubset(revision.constraints)
            )
    elif isinstance(action, ChangeSet) and len(action.actions) == 3:
        root = tree.nodes.get(tree.focused_root_id)
        supported = root is not None and root.status == "blocked" and tree.active_node_id is None
        if supported:
            supported = action.actions == [
                ResolveInterpretation(interpretation_id=item.id, resolution="continuation"),
                TransitionNode(node_id=root.id, status="pending", reason=_RESUME_BLOCKED_REASON),
                TransitionNode(node_id=root.id, status="active", reason=_RESUME_BLOCKED_REASON),
            ]
    elif isinstance(action, ChangeSet) and len(action.actions) == 2:
        resolution, focus = action.actions
        if isinstance(resolution, ResolveNewObjective) and isinstance(focus, ChangeFocus):
            expected_id = f"root:{sha256(item.id.encode()).hexdigest()}"
            root = resolution.root
            supported = (
                resolution.interpretation_id == item.id and root.id == expected_id
                and root.parent_id is None and root.source == item.source
                and (
                    root.outcome == item.user_text
                    or root.outcome in {
                        entry["user_text"]
                        for entry in _resume_candidates(state, turn_id, limit=None)
                    }
                )
                and root.criteria == [Criterion(id="request", description=root.outcome)]
                and root.status == "pending" and root.required
                and not root.evidence_ids and not root.completion_evidence
                and focus.root_id == root.id and focus.active_node_id == root.id
            )
    if not supported or operation.id != f"interpret:{item.id}:{operation.expected_revision}":
        raise ObjectiveRuntimeError("pending_checkpoint", "unsupported semantic recovery operation")
    return ValidationContext(
        source_turn_id=turn_id, authorized_user_turn_ids=frozenset({turn_id}),
    )
