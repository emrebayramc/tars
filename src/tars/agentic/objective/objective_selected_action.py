"""Admit a user-selected next action without reclassifying its intent."""
from __future__ import annotations

from hashlib import sha256

from tars.agentic.objective.conversation_transition import (
    ConversationTransitionOut,
    persist_conversation_transition,
)
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    Criterion,
    Node,
    Operation,
    ResolveInterpretation,
    ResolveNewObjective,
    Source,
    TransitionNode,
)
from tars.server.selected_next_action import parse_selected_action, validate_selected_next_action


def _only_selected_failed_attempts_pending(state, tree, item, source_uid, turn_id):
    pending = [
        prior for prior in tree.interpretations.values()
        if prior.id != item.id and prior.status == "needs_clarification"
    ]
    if not pending:
        return True
    history = state.get("history") or []
    source_index = next((
        index for index, entry in enumerate(history)
        if isinstance(entry, dict) and entry.get("role") == "assistant"
        and entry.get("turn_uid") == source_uid
    ), None)
    if source_index is None:
        return False
    attempts = {
        entry.get("turn_uid") for entry in history[source_index + 1:]
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") != turn_id and entry.get("content") == item.user_text
    }
    failed_intake_turns = {
        turn.get("turn_uid") for turn in state.get("turns") or []
        if isinstance(turn, dict) and turn.get("status") == "failed"
        and isinstance(turn.get("extras"), dict)
        and isinstance(turn["extras"].get("failure"), dict)
        and turn["extras"]["failure"].get("stage") == "semantic_intake"
        and isinstance(turn["extras"]["failure"].get("kind"), str)
        and turn["extras"]["failure"].get("kind") in {"unavailable", "invalid_output", "rejected"}
    }
    return all(
        prior.source.turn_id in attempts and prior.source.turn_id in failed_intake_turns
        and prior.user_text == item.user_text
        for prior in pending
    )


def selected_action_choice(state, item, turn_id):
    records = [
        entry for entry in state.get("history", [])
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    if len(records) != 1:
        return None
    extras = records[0].get("extras") or {}
    source = extras.get("selected_next_action_source")
    if source is None:
        return None
    source_uid, selected_scope = parse_selected_action(source)
    kind, offered_scope = validate_selected_next_action(
        state, source_uid, item.user_text, current_turn_uid=turn_id,
        selected_scope=selected_scope,
    )
    return source_uid, selected_scope, kind, offered_scope


def selected_action_operation(state, tree, item, turn_id):
    choice = selected_action_choice(state, item, turn_id)
    if choice is None:
        return None
    source_uid, selected_scope, kind, offered_scope = choice
    if selected_scope != "continuation" or (
        kind == "execute" and offered_scope != "continuation"
    ):
        return None
    if not _only_selected_failed_attempts_pending(state, tree, item, source_uid, turn_id):
        return None
    root = tree.nodes.get(tree.focused_root_id)
    new_root = root is None or root.status in {"completed", "cancelled", "superseded"}
    action_id = sha256(item.id.encode()).hexdigest()
    root_id = f"root:{action_id}" if new_root else root.id
    constraints = []
    partials = []
    if root is not None:
        from tars.agentic.objective.objective_local_constraints import (
            pending_local_scope,
            pending_local_scope_partials,
        )

        partials = pending_local_scope_partials(tree, root.id)
        if new_root:
            constraints.extend(root.constraints)
        else:
            constraints.extend(pending_local_scope(tree, root.id) or [])
        active = tree.nodes.get(tree.active_node_id)
        while active is not None and active.id != root_id:
            constraints.extend(active.constraints)
            active = tree.nodes.get(active.parent_id)
    constraints = list(dict.fromkeys(constraints))
    step = Node(
        id=f"step:{action_id}", parent_id=root_id, outcome=item.user_text,
        source=item.source, criteria=[Criterion(id="request", description=item.user_text)],
        constraints=constraints,
    )
    actions = []
    if new_root:
        actions.append(ResolveNewObjective(
            interpretation_id=item.id,
            root=Node(
                id=root_id, outcome=root.outcome if root is not None else item.user_text,
                source=item.source,
                criteria=[Criterion(id="request", description=item.user_text)],
                constraints=constraints,
            ),
        ))
    else:
        actions.append(ResolveInterpretation(
            interpretation_id=item.id, resolution="continuation",
        ))
        if root.status == "blocked":
            actions.append(TransitionNode(
                node_id=root_id, status="pending",
                reason="User selected a next action for the blocked objective",
            ))
    actions.extend([
        CreateNode(node=step),
        ChangeFocus(root_id=root_id, active_node_id=step.id),
    ])
    transition = ConversationTransitionOut(
        intent="new_task" if root is None else "continuation",
        objective_update="replace" if root is None else "preserve_main",
        scope=item.user_text if len(item.user_text) <= 500 else "",
        response_constraints=constraints,
        partially_superseded_constraints=[text for text in partials if text in constraints],
        rationale="The user explicitly selected this recorded next action.",
    )
    intake_transition = transition.model_dump(exclude={
        "partially_superseded_constraints",
    } if not transition.partially_superseded_constraints else set())
    intake_transition.update(
        selected_next_action_source=source_uid, semantic_verified=True,
        selected_next_action_scope=selected_scope,
        local_step_verified=True,
    )
    return Operation(
        session_id=tree.session_id, id=f"interpret:{item.id}:{tree.revision}",
        expected_revision=tree.revision, source=Source(turn_id=turn_id),
        action=ChangeSet(actions=actions), intake_transition=intake_transition,
    ), transition


def publish_selected_action(candidate, item, transition):
    from tars.agentic.objective.task_model_classifier_payload import _evidence_fingerprint

    persist_conversation_transition(
        candidate, transition, user_text=item.user_text,
        evidence_fingerprint=_evidence_fingerprint(item.user_text, candidate),
    )


def restore_selected_action(state, tree):
    """Restore a committed user choice after a lost publication or restart."""
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

    turn_id = state.get("_current_turn_uid")
    item = next((entry for entry in tree.interpretations.values()
                 if entry.source.turn_id == turn_id and entry.status == "applied"), None)
    if item is None:
        return
    receipt = next((
        receipt for receipt in reversed(tree.history)
        if receipt.operation.source.turn_id == turn_id
        and receipt.operation.source.call_id is None
        and (
            (receipt.operation.intake_transition or {}).get("selected_action_scope")
            or (receipt.operation.intake_transition or {}).get("selected_next_action_scope")
        )
    ), None)
    if receipt is None:
        return
    intake = receipt.operation.intake_transition
    scope = intake.get("selected_action_scope") or intake.get("selected_next_action_scope")
    choice = selected_action_choice(state, item, turn_id)
    if (choice is None or choice[1] != scope
            or (intake.get("selected_next_action_source")
                and intake["selected_next_action_source"] != choice[0])):
        raise ObjectiveRuntimeError("pending_checkpoint", "selected action record mismatched")
    transition = ConversationTransitionOut.model_validate(intake)
    publish_selected_action(state, item, transition)
    state["_selected_action_choice"] = {"turn_uid": turn_id, "scope": scope}
    if intake.get("selected_next_action_source"):
        state["_selected_next_action_admitted_turn_uid"] = turn_id
    else:
        state.pop("_selected_next_action_admitted_turn_uid", None)
