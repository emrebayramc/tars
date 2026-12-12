"""Pure transition validation. Callers must durably commit candidates before publishing them."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from tars.agentic.objective.objective_state import (
    AttachEvidence,
    ChangeFocus,
    ChangeSet,
    ChecklistSelection,
    CreateNode,
    Interpretation,
    ObjectiveState,
    Operation,
    Receipt,
    RecordConstraints,
    RecordTurn,
    ResolveInterpretation,
    ResolveNewObjective,
    ReviseNode,
    Revision,
    SelectChecklist,
    TransitionNode,
)

TERMINAL = {"completed", "cancelled", "superseded"}


@dataclass(frozen=True)
class ValidationContext:
    """Trusted caller inputs, never populated from model operation arguments.

    Accepted checks bind a node, criterion and receipt to a verified acceptance
    result, rather than assuming that a known evidence ID proves success.
    """

    source_turn_id: str
    source_call_id: str | None = None
    authorized_user_turn_ids: frozenset[str] = field(default_factory=frozenset)
    known_evidence_ids: frozenset[str] = field(default_factory=frozenset)
    accepted_checks: frozenset[tuple[str, str, str]] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Reduction:
    status: Literal["applied", "already_applied", "revision_conflict", "invalid_operation"]
    state: ObjectiveState
    receipt: Receipt | None = None
    error: str = ""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _revise(state: ObjectiveState, revision: Revision) -> str:
    node = state.nodes[revision.node_id]
    _require(node.status not in TERMINAL, "cannot revise a terminal node")
    node.outcome = revision.outcome
    node.criteria = [criterion.model_copy(deep=True) for criterion in revision.criteria]
    node.constraints = list(revision.constraints)
    node.completion_evidence = {}
    return node.id


def _focus(state: ObjectiveState, root_id: str, active_id: str | None,
           *, verified_local_scope: list[str] | None = None) -> None:
    root = state.nodes[root_id]
    _require(root.parent_id is None, "focus must select a root")
    if active_id is not None:
        from tars.agentic.objective.objective_local_constraints import pending_local_scope

        required = (verified_local_scope if verified_local_scope is not None
                    else pending_local_scope(state, root_id))
        _require(required is None or active_id != root_id, "local work needs a child step")
        node = state.nodes[active_id]
        _require(node.status not in TERMINAL | {"blocked"},
                 "node cannot be activated while blocked or terminal; choose a new "
                 "authorized child step or resolve the block before focusing it")
        path = []
        ancestor = node
        while True:
            path.append(ancestor)
            if ancestor.parent_id is None:
                break
            ancestor = state.nodes[ancestor.parent_id]
            _require(ancestor.status not in TERMINAL | {"blocked"}, "ancestor is closed or blocked")
        _require(ancestor.id == root_id, "active node is outside selected root")
        existing_constraints = set(node.constraints) | set(
            text for part in path[1:] for text in part.constraints
        )
        node.constraints.extend(constraint for constraint in dict.fromkeys(required or [])
                                if constraint not in existing_constraints)
    if state.active_node_id is not None:
        state.nodes[state.active_node_id].status = "pending"
    state.focused_root_id = root_id
    state.active_node_id = active_id
    if active_id is not None:
        state.nodes[active_id].status = "active"


def _supersede_interpretations(
    state: ObjectiveState, current_id: str, prior_ids: list[str],
) -> None:
    earlier = list(state.interpretations).index(current_id)
    if len(prior_ids) != len(set(prior_ids)):
        raise ValueError("duplicate superseded interpretation")
    for prior_id in prior_ids:
        _require(
            prior_id in list(state.interpretations)[:earlier]
            and state.interpretations[prior_id].status == "needs_clarification",
            "only earlier unresolved interpretations can be superseded",
        )
        state.interpretations[prior_id].status = "applied"
        state.interpretations[prior_id].error_ref = f"superseded by {current_id}"


def _never_started(state: ObjectiveState, node_id: str, operation: Operation) -> bool:
    for historical in [*(receipt.operation for receipt in state.history), operation]:
        action = historical.action
        actions = action.actions if isinstance(action, ChangeSet) else [action]
        for change in actions:
            if isinstance(change, ResolveInterpretation):
                actions_to_check = change.changes
            else:
                actions_to_check = [change]
            if any(
                (isinstance(item, ChangeFocus) and item.active_node_id == node_id)
                or (isinstance(item, TransitionNode) and item.node_id == node_id
                    and item.status == "active")
                or (isinstance(item, AttachEvidence) and item.node_id == node_id)
                for item in actions_to_check
            ):
                return False
    return True


def _prune_unstarted_superseded(
    state: ObjectiveState, node_id: str, operation: Operation,
) -> bool:
    node = state.nodes[node_id]
    if (node.status != "superseded" or node.parent_id is None
            or node.evidence_ids or node.completion_evidence
            or not _never_started(state, node_id, operation)
            or any(child.parent_id == node_id for child in state.nodes.values())):
        return False
    del state.nodes[node_id]
    for selection in state.checklist_selections.values():
        if node_id in selection.node_ids:
            selection.node_ids.remove(node_id)
            selection.revision = state.revision + 1
    return True


def _prune_retired_nodes(state: ObjectiveState, operation: Operation) -> None:
    while True:
        pruned = False
        for node_id in tuple(state.nodes):
            if node_id in state.nodes and _prune_unstarted_superseded(state, node_id, operation):
                pruned = True
        if not pruned:
            return


def _apply(state: ObjectiveState, op: Operation, context: ValidationContext,
           *, admitted_correction_cleanup=False) -> list[str]:
    action = op.action
    authorized = op.source.turn_id in context.authorized_user_turn_ids
    if isinstance(action, ChangeSet):
        first = action.actions[0] if action.actions else None
        transition = op.intake_transition or {}
        if transition.get("primary_turn") is True:
            from hashlib import sha256

            item = state.interpretations.get(transition.get("interpretation_id"))
            _require(
                authorized and op.source.call_id is None and item is not None
                and item.source == op.source
                and transition.get("request_sha256") == sha256(item.user_text.encode()).hexdigest(),
                "primary admission must reference the authenticated user request",
            )
        partials = transition.get("partially_superseded_constraints")
        if partials is not None:
            scope = transition.get("response_constraints")
            _require(
                authorized and transition.get("local_step_verified") is True
                and isinstance(scope, list) and all(isinstance(text, str) for text in scope)
                and isinstance(partials, list)
                and all(isinstance(text, str) for text in partials)
                and len(partials) == len(set(partials)) and set(partials).issubset(scope),
                "invalid partially superseded local constraints",
            )
        if transition.get("local_scope_repair_verified") is True:
            _require(
                op.source.call_id is not None and authorized and len(action.actions) == 2
                and isinstance(first, ReviseNode)
                and isinstance(action.actions[1], ChangeFocus)
                and action.actions[1].root_id == state.focused_root_id
                and action.actions[1].active_node_id == state.active_node_id
                and first.revision.node_id == state.active_node_id
                and transition.get("scope_node_id") == state.active_node_id
                and transition.get("response_constraints") == first.revision.constraints,
                "invalid verified active scope repair",
            )
        correction_cleanup = (
            op.source.call_id is None and authorized
            and transition.get("semantic_verified") is True
            and transition.get("independent_correction_verified") is True
            and isinstance(first, ResolveInterpretation) and first.resolution == "correction"
            and first.revision is not None and first.revision.node_id == state.focused_root_id
            and first.interpretation_id in state.interpretations
            and state.interpretations[first.interpretation_id].source.turn_id == op.source.turn_id
        )
        if correction_cleanup:
            from tars.agentic.objective.objective_correction_actions import correction_cleanup_actions

            _require(
                action.actions[1:] == correction_cleanup_actions(
                    state, transition.get("compatible_node_ids") or [],
                ), "correction cleanup does not match verified compatible work",
            )
        affected = []
        for index, item in enumerate(action.actions):
            cleanup = correction_cleanup and index > 0
            affected.extend(_apply(
                state, op.model_copy(update={"action": item}), context,
                admitted_correction_cleanup=cleanup,
            ))
        return list(dict.fromkeys(affected))
    if isinstance(action, ResolveNewObjective):
        item = state.interpretations[action.interpretation_id]
        _require(item.status != "applied", "interpretation already resolved")
        _require(item.source.turn_id == op.source.turn_id, "resolution belongs to another turn")
        _require(authorized, "new objective needs user authorization")
        _require(action.root.parent_id is None, "new objective must be a root")
        _supersede_interpretations(
            state, item.id, action.superseded_interpretation_ids,
        )
        item.status = "applied"
        _apply(state, op.model_copy(update={"action": CreateNode(node=action.root)}), context)
        _focus(state, action.root.id, None)
        return [action.root.id]
    if isinstance(action, RecordTurn):
        _require(op.source.call_id is None, "turn recording requires a user source")
        _require(action.interpretation_id not in state.interpretations, "turn already recorded")
        _require(
            all(
                item.source.turn_id != op.source.turn_id
                for item in state.interpretations.values()
            ),
            "source turn already recorded",
        )
        state.interpretations[action.interpretation_id] = Interpretation(
            id=action.interpretation_id, source=op.source, user_text=action.user_text,
        )
        return []
    if isinstance(action, ResolveInterpretation):
        item = state.interpretations[action.interpretation_id]
        primary_approval = (
            (op.intake_transition or {}).get("primary_turn") is True
            and (op.intake_transition or {}).get("approval_continuation") is True
            and action.resolution == "continuation"
            and action.revision is None and not action.changes
            and not action.superseded_interpretation_ids
            and authorized and item.source == op.source
        )
        _require(item.status != "applied" or primary_approval, "interpretation already resolved")
        _require(item.source.turn_id == op.source.turn_id, "resolution belongs to another turn")
        _require(
            not action.superseded_interpretation_ids or (
                authorized and (
                    action.resolution == "correction" or (
                        action.resolution == "continuation"
                        and op.intake_transition is not None
                        and op.intake_transition.get("semantic_verified") is True
                    )
                )
            ), "superseding unresolved intake requires an authorized, verified resolution",
        )
        if action.resolution == "correction":
            _require(
                authorized and (action.revision is not None or bool(action.changes)),
                "correction needs authorization and changes",
            )
            affected = [_revise(state, action.revision)] if action.revision is not None else []
            _supersede_interpretations(
                state, item.id, action.superseded_interpretation_ids,
            )
        else:
            _require(
                action.revision is None and not action.changes,
                "changes require a correction resolution",
            )
            affected = []
            if action.superseded_interpretation_ids:
                _supersede_interpretations(
                    state, item.id, action.superseded_interpretation_ids,
                )
        item.status = (
            "needs_clarification" if action.resolution == "needs_clarification" else "applied"
        )
        item.error_ref = action.error_ref
        for change in action.changes:
            affected.extend(_apply(state, op.model_copy(update={"action": change}), context))
        return list(dict.fromkeys(affected))

    _require(state.mutation_allowed_for(op) or admitted_correction_cleanup,
             "unresolved interpretation blocks objective mutations")
    if isinstance(action, RecordConstraints):
        metadata = op.intake_transition or {}
        _require(
            authorized and op.source.call_id is not None
            and action.root_id == state.focused_root_id
            and state.nodes[action.root_id].status in TERMINAL
            and metadata.get("primary_scope_update") is True
            and metadata.get("constraints_selected") is True,
            "constraint-only receipt requires a settled objective and authorized source",
        )
        return []
    if isinstance(action, SelectChecklist):
        _require(action.root_id == state.focused_root_id, "select the checklist root first")
        state.checklist_selections[action.root_id] = ChecklistSelection(
            node_ids=list(action.node_ids), revision=state.revision + 1,
        )
        return list(action.node_ids)
    if isinstance(action, CreateNode):
        node = action.node
        _require(node.id not in state.nodes and not any(
            node.id in receipt.affected_node_ids for receipt in state.history
        ), "node already exists")
        _require(node.source == op.source, "node source does not match operation")
        _require(node.status == "pending", "new nodes must be pending")
        _require(
            not node.evidence_ids and not node.completion_evidence, "attach evidence separately",
        )
        if node.parent_id is None:
            _require(authorized, "root creation needs user authorization")
            if op.intake_transition and op.intake_transition.get("tool_root_admission") is True:
                _require(op.intake_transition.get("tool_root_verified") is True,
                         "successor objective needs semantic verification")
                current = next((item for item in state.interpretations.values()
                                if item.source.turn_id == op.source.turn_id), None)
                _require(current is not None and current.status == "applied",
                         "successor objective needs an applied user request")
                _require(current is next(reversed(state.interpretations.values())),
                         "successor objective must follow the latest user request")
                earlier = list(state.interpretations).index(current.id)
                pending = [item.id for item in list(state.interpretations.values())[:earlier]
                           if item.status == "needs_clarification"]
                _supersede_interpretations(state, current.id, pending)
        else:
            parent = state.nodes[node.parent_id]
            _require(parent.status not in TERMINAL, "cannot add work to a terminal parent")
        state.nodes[node.id] = node.model_copy(deep=True)
        return [node.id]
    if isinstance(action, ChangeFocus):
        if state.focused_root_id != action.root_id:
            _require(authorized, "switching roots needs user authorization")
        transition = op.intake_transition or {}
        verified_scope = None
        if (op.source.call_id is None and (
                transition.get("local_step_verified") is True
                or transition.get("primary_turn") is True)
                and action.active_node_id is not None
                and state.nodes[action.active_node_id].source == op.source):
            verified_scope = transition.get("response_constraints") or []
        elif (op.source.call_id is not None and authorized
              and transition.get("local_scope_repair_verified") is True
              and transition.get("scope_node_id") == action.active_node_id):
            verified_scope = transition.get("response_constraints") or []
        elif (op.source.call_id is not None and authorized
              and transition.get("primary_scope_update") is True
              and "response_constraints" in transition):
            if "primary_focus_constraints" in transition:
                scopes = transition["primary_focus_constraints"]
                _require(isinstance(scopes, dict), "invalid per-focus restrictions")
                verified_scope = (
                    [] if action.active_node_id is None else scopes.get(action.active_node_id)
                )
                _require(
                    isinstance(verified_scope, list)
                    and all(isinstance(text, str) for text in verified_scope),
                    "focus requires its recorded restriction scope",
                )
            else:
                verified_scope = transition["response_constraints"]
        _focus(state, action.root_id, action.active_node_id,
               verified_local_scope=verified_scope)
        return [action.root_id] + ([action.active_node_id] if action.active_node_id else [])
    if isinstance(action, ReviseNode):
        _require(authorized, "scope revision needs user authorization")
        return [_revise(state, action.revision)]
    if isinstance(action, AttachEvidence):
        node = state.nodes[action.node_id]
        _require(action.evidence_id in context.known_evidence_ids, "unknown evidence")
        if action.supersedes is not None:
            _require(action.supersedes in node.evidence_ids, "superseded evidence is not attached")
            node.evidence_ids.remove(action.supersedes)
        _require(action.evidence_id not in node.evidence_ids, "evidence already attached")
        node.evidence_ids.append(action.evidence_id)
        return [node.id]
    if isinstance(action, TransitionNode):
        node = state.nodes[action.node_id]
        _require(node.status not in TERMINAL, "terminal nodes cannot transition")
        if (action.status == "active" and node.status == "active"
                and state.active_node_id == node.id):
            _require(not action.completion_evidence, "completion evidence requires completion")
            return [node.id]
        _require(node.status != action.status, "status is unchanged")
        if action.status == "active":
            _require(state.focused_root_id is not None, "select a root first")
            _focus(state, state.focused_root_id, node.id)
        else:
            if action.status in {"cancelled", "superseded"}:
                _require(authorized, "retiring work needs user authorization")
            if action.status in TERMINAL:
                children = [child for child in state.nodes.values() if child.parent_id == node.id]
                if action.status != "completed":
                    _require(
                        all(child.status in TERMINAL for child in children), "open children remain",
                    )
                if action.status == "completed":
                    _require(
                        all(child.status in {"completed", "superseded"}
                            for child in children if child.required),
                        "required children did not complete",
                    )
                    criteria = {criterion.id for criterion in node.criteria}
                    _require(
                        set(action.completion_evidence) == criteria, "acceptance checks missing",
                    )
                    for criterion, evidence in action.completion_evidence.items():
                        _require(bool(evidence), "empty acceptance evidence")
                        for evidence_id in evidence:
                            _require(
                                evidence_id in node.evidence_ids,
                                "completion evidence not attached",
                            )
                            _require(evidence_id in context.known_evidence_ids, "unknown evidence")
                            _require(
                                (node.id, criterion, evidence_id) in context.accepted_checks,
                                "evidence does not verify this acceptance criterion",
                            )
                    node.completion_evidence = action.completion_evidence
            node.status = action.status
            if state.active_node_id == node.id:
                state.active_node_id = None
        if action.status != "completed":
            _require(not action.completion_evidence, "completion evidence requires completion")
        return [node.id]
    raise ValueError("unsupported action")


def reduce_objective_state(
    state: ObjectiveState, operation: Operation, context: ValidationContext,
) -> Reduction:
    """Return an isolated candidate; no locks, storage, dispatch or publication occurs here."""
    try:
        current = ObjectiveState.model_validate(state.model_dump())
        op = Operation.model_validate(operation.model_dump())
        _require(op.session_id == current.session_id, "session mismatch")
        _require(
            (op.source.turn_id, op.source.call_id)
            == (context.source_turn_id, context.source_call_id),
            "source does not match trusted caller",
        )
        for receipt in current.history:
            if receipt.operation.id == op.id:
                _require(receipt.operation == op, "operation ID reused with different content")
                return Reduction("already_applied", current, receipt)
        if op.expected_revision != current.revision:
            return Reduction("revision_conflict", current, error="expected revision does not match")
        candidate = current.model_copy(deep=True)
        affected = _apply(candidate, op, context)
        _prune_retired_nodes(candidate, op)
        candidate.revision += 1
        receipt = Receipt(operation=op, revision=candidate.revision, affected_node_ids=affected)
        candidate.history.append(receipt)
        candidate = ObjectiveState.model_validate(candidate.model_dump())
        return Reduction("applied", candidate, candidate.history[-1])
    except (ValueError, KeyError) as exc:
        return Reduction("invalid_operation", state.model_copy(deep=True), error=str(exc))
