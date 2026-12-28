"""Source-bound live turn admission; interpretation belongs to the primary agent."""
from __future__ import annotations

import json
from hashlib import sha256
from textwrap import shorten

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    Criterion,
    Node,
    Operation,
    ResolveInterpretation,
    ResolveNewObjective,
    TransitionNode,
)

_TERMINAL = frozenset({"completed", "cancelled", "superseded"})


def request_outcome(text):
    return text if len(text) <= 1000 else shorten(text, width=320, placeholder="...")


def primary_scope_receipt(tree, turn_id):
    return next((
        receipt for receipt in reversed(tree.history)
        if receipt.operation.source.turn_id == turn_id
        and (receipt.operation.intake_transition or {}).get("primary_turn") is True
    ), None)


def primary_scope_for_state(state):
    scope = state.get("_primary_turn_scope")
    return scope if (
        isinstance(scope, dict)
        and scope.get("turn_uid") == state.get("_current_turn_uid")
        and scope.get("turn_id") == state.get("_current_turn_id")
    ) else None


def _instruction_delta(tree, root_id):
    """Keep original instructions available without making old work a new demand."""
    from tars.agentic.objective.objective_constraint_origins import local_constraint_origins
    from tars.agentic.objective.objective_local_constraints import pending_local_scope

    previous = next((
        receipt.operation for receipt in reversed(tree.history)
        if any((receipt.operation.intake_transition or {}).get(flag) is True
               for flag in ("primary_turn", "primary_scope_update"))
        and receipt.operation.intake_transition.get("root_id") == root_id
    ), None)
    if previous is not None:
        source = previous.source.turn_id
        return [{
            "id": f"user-request:{source}", "source_turn_uid": source,
            "scope": "conversation",
        }], previous.id
    root = tree.nodes.get(root_id)
    texts = list(dict.fromkeys([
        *(root.constraints if root is not None else []),
        *(pending_local_scope(tree, root_id) or []),
    ]))
    origins = local_constraint_origins(tree, root_id, texts)
    return [{
        "id": "instruction:" + sha256(text.encode()).hexdigest(),
        "text": text,
        "source_turn_uid": (origins.get(text.strip()) or {}).get("turn_id"),
        "scope": "historical",
    } for text in dict.fromkeys(texts)], None


def instruction_history(tree, operation):
    by_id = {receipt.operation.id: receipt.operation for receipt in tree.history}
    lineage = []
    seen = set()
    while operation is not None:
        if operation.id in seen:
            raise ObjectiveRuntimeError("invalid_output", "instruction lineage contains a cycle")
        seen.add(operation.id)
        metadata = operation.intake_transition or {}
        delta = metadata.get("prior_instructions") or []
        if not isinstance(delta, list) or any(
            not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
            or not entry["id"] or not isinstance(entry.get("scope"), str)
            or entry.get("scope") not in {
                "historical", "conversation", "session", "objective", "turn",
            } for entry in delta
        ):
            raise ObjectiveRuntimeError("invalid_output", "invalid source instruction delta")
        lineage.append(delta)
        parent = metadata.get("prior_scope_id")
        if parent is not None and not isinstance(parent, str):
            raise ObjectiveRuntimeError("invalid_output", "invalid instruction lineage reference")
        if parent is not None and parent not in by_id:
            raise ObjectiveRuntimeError("invalid_output", "instruction lineage source is missing")
        operation = by_id.get(parent)
    result = {}
    for delta in reversed(lineage):
        for entry in delta:
            result[entry["id"]] = entry
    return list(result.values())


def primary_admission_operation(
    tree, item, *, new_goal=False, approval_call_id=None, continuation=False,
    question_option=None, selected_action=None, state=None,
):
    root = tree.nodes.get(tree.focused_root_id)
    retain_settled = (
        root is not None and root.status in _TERMINAL and item.status != "applied"
        and not (new_goal or continuation or selected_action)
        and approval_call_id is None and question_option is None
    )
    new_root = (root is None or (root.status in _TERMINAL and not retain_settled) or new_goal
                or (question_option or {}).get("scope") == "new_goal")
    key = sha256(item.id.encode()).hexdigest()
    root_id = f"request-root:{key}" if new_root else root.id
    step_id = f"request-step:{key}"
    restrictions = list(root.constraints) if root is not None else []
    from tars.agentic.primary.primary_constraints import inherited_constraints, selected_successor_constraints

    records = inherited_constraints(tree, root.id, new_goal=new_root) if root is not None else []
    offered_records = selected_successor_constraints(tree, selected_action, step_id, state) if (
        new_root and approval_call_id is None and question_option is None
    ) else None
    if offered_records is not None:
        records = offered_records
    previously_selected = False
    if root is not None and (
        approval_call_id is not None
        or not new_root and (continuation or (question_option or {}).get("scope") == "continuation")
    ):
        from tars.agentic.primary.primary_constraints import latest_scope_operation

        previous = latest_scope_operation(tree, root.id)
        if previous is not None:
            records = (previous.intake_transition or {}).get("constraint_records")
            previously_selected = (
                (previous.intake_transition or {}).get("constraints_selected") is True
            )
    if (not new_root and tree.active_node_id is None and approval_call_id is None):
        from tars.agentic.primary.primary_constraints import constraints_for_work

        # New work is a child of the root, not a child of the settled milestone.
        records = constraints_for_work(tree, records, root.id)
    if records is not None:
        restrictions = list(dict.fromkeys(record["quote"] for record in records))
    prior, prior_scope_id = _instruction_delta(tree, root.id) if root is not None else ([], None)
    previous_step = tree.nodes.get(tree.active_node_id)
    from tars.agentic.primary.primary_work_state import settled_work_node

    previous_work = previous_step or settled_work_node(tree)
    metadata = {
        "primary_turn": True, "root_id": root_id,
        "request_sha256": sha256(item.user_text.encode()).hexdigest(),
        "interpretation_id": item.id,
        "request_step_id": step_id,
        "previous_step_id": previous_work.id if previous_work is not None else None,
        "prior_instructions": prior,
        "prior_scope_id": prior_scope_id,
        "response_constraints": restrictions,
        "constraint_records": records, "constraints_selected": False,
    }
    if offered_records is not None:
        metadata["selected_next_action_source"] = selected_action[0]
        metadata["root_constraints"] = list(dict.fromkeys(
            record["quote"] for record in offered_records if record["scope"] != "turn"
        ))
    if question_option is not None:
        metadata["question_option"] = question_option
    if continuation and not new_root and records is not None:
        metadata["constraints_selected"] = previously_selected
    if retain_settled:
        metadata.update(request_step_id=None, retained_settled_root=True)
        return Operation(
            session_id=tree.session_id, id=f"primary:{item.id}:{tree.revision}",
            expected_revision=tree.revision, source=item.source,
            action=ChangeSet(actions=[ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
            )]),
            intake_transition=metadata,
        )
    outcome = request_outcome(item.user_text)
    actions = []
    if approval_call_id is not None:
        metadata.update(approval_continuation=True, approved_call_id=approval_call_id)
        metadata["root_id"] = root.id if root is not None else None
        metadata["request_step_id"] = previous_step.id if previous_step is not None else None
        metadata["response_constraints"] = list(
            previous_step.constraints if previous_step is not None else restrictions
        )
        metadata["constraints_selected"] = previously_selected
        return Operation(
            session_id=tree.session_id, id=f"primary:{item.id}:{tree.revision}",
            expected_revision=tree.revision, source=item.source,
            action=ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
            ),
            intake_transition=metadata,
        )
    if ((question_option or {}).get("scope") == "continuation"
            and not new_root and previous_step is not None):
        metadata.update(
            request_step_id=previous_step.id,
            response_constraints=list(previous_step.constraints),
            constraints_selected=previously_selected,
        )
        return Operation(
            session_id=tree.session_id, id=f"primary:{item.id}:{tree.revision}",
            expected_revision=tree.revision, source=item.source,
            action=ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
            ),
            intake_transition=metadata,
        )
    if not new_root and previous_step is not None and previous_step.status == "active":
        from tars.agentic.primary.primary_constraints import latest_scope_operation

        previous = latest_scope_operation(tree, root.id)
        retained = (previous.intake_transition or {}).get("constraint_records") if previous else None
        if retained is not None:
            metadata["constraint_records"] = retained
            metadata["response_constraints"] = list(dict.fromkeys(
                record["quote"] for record in retained
            ))
        metadata.update(request_step_id=previous_step.id, retained_work=True)
        if item.status != "applied":
            actions.append(ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
            ))
        # Admission records the message, not its meaning. The primary agent can
        # refine, replace, or finish the selected work after reading the new request.
        actions.append(ChangeFocus(root_id=root_id, active_node_id=previous_step.id))
        return Operation(
            session_id=tree.session_id, id=f"primary:{item.id}:{tree.revision}",
            expected_revision=tree.revision, source=item.source,
            action=ChangeSet(actions=actions), intake_transition=metadata,
        )
    if new_root:
        node = Node(
            id=root_id, outcome=outcome, source=item.source,
            criteria=[Criterion(id="request", description=outcome)],
            constraints=metadata.get("root_constraints", restrictions),
        )
        actions.append(
            ResolveNewObjective(interpretation_id=item.id, root=node)
            if item.status != "applied" else CreateNode(node=node)
        )
    else:
        if item.status != "applied":
            actions.append(ResolveInterpretation(
                interpretation_id=item.id, resolution="continuation",
            ))
        if root.status == "blocked":
            actions.append(TransitionNode(
                node_id=root_id, status="pending",
                reason="A new user request selects work under this objective",
            ))
    actions.extend([
        CreateNode(node=Node(
            id=step_id, parent_id=root_id, outcome=outcome, source=item.source,
            criteria=[Criterion(id="request", description=outcome)],
            constraints=restrictions, required=False,
        )),
        ChangeFocus(root_id=root_id, active_node_id=step_id),
    ])
    return Operation(
        session_id=tree.session_id, id=f"primary:{item.id}:{tree.revision}",
        expected_revision=tree.revision, source=item.source,
        action=ChangeSet(actions=actions), intake_transition=metadata,
    )


def primary_recovery_context(state, tree, operation):
    metadata = operation.intake_transition or {}
    item = next((item for item in tree.interpretations.values()
                 if item.source.turn_id == operation.source.turn_id), None)
    users = [entry for entry in state.get("history") or []
             if isinstance(entry, dict) and entry.get("role") == "user"
             and entry.get("turn_uid") == operation.source.turn_id]
    if (metadata.get("primary_turn") is not True or operation.source.call_id is not None
            or item is None or len(users) != 1 or users[0].get("content") != item.user_text
            or metadata.get("interpretation_id") != item.id
            or metadata.get("request_sha256") != sha256(item.user_text.encode()).hexdigest()):
        raise ObjectiveRuntimeError("pending_checkpoint", "primary request source mismatched")
    choice = None
    offer_uid = metadata.get("selected_next_action_source")
    if (metadata.get("selected_new_goal") or metadata.get("selected_continuation")
            or metadata.get("selected_scope") or offer_uid):
        from tars.agentic.objective.objective_selected_action import selected_action_choice

        choice = selected_action_choice(state, item, operation.source.turn_id)
        expected_scope = metadata.get("selected_scope")
        if expected_scope is None and not offer_uid:
            expected_scope = "new_goal" if metadata.get("selected_new_goal") else "continuation"
        if choice is None or choice[1] != expected_scope or (offer_uid and choice[0] != offer_uid):
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "selected continuation source changed",
            )
    if not any(receipt.operation == operation for receipt in tree.history):
        approval_call_id = None
        if metadata.get("approval_continuation") is True:
            from tars.agentic.objective.objective_approval_intake import approved_tool_intake

            if approved_tool_intake(state, {}, tree, item, item.source.turn_id) is None:
                raise ObjectiveRuntimeError("pending_checkpoint", "original approval unavailable")
            approval_call_id = (state.get("pending_tool") or {}).get("id")
            if approval_call_id != metadata.get("approved_call_id"):
                raise ObjectiveRuntimeError("pending_checkpoint", "approved invocation changed")
        question_option = None
        if metadata.get("question_option") is not None:
            from tars.agentic.objective.objective_successor_context import selected_question_option

            question_option = selected_question_option(state, item)
            if question_option != metadata["question_option"]:
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "selected question answer changed",
                )
        if metadata.get("retained_settled_root") is True:
            from tars.agentic.objective.objective_selected_action import selected_action_choice
            from tars.agentic.objective.objective_successor_context import selected_question_option

            if (selected_action_choice(state, item, operation.source.turn_id) is not None
                    or selected_question_option(state, item) is not None):
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "settled-root intake cannot replace a selected action",
                )
        from tars.agentic.primary.primary_admission_recovery import verify_primary_admission

        verify_primary_admission(
            tree, item, operation,
            approval_call_id=approval_call_id,
            question_option=question_option,
            selected_action=choice, state=state,
        )
    return ValidationContext(
        source_turn_id=operation.source.turn_id,
        authorized_user_turn_ids=frozenset({operation.source.turn_id}),
    )


def publish_primary_scope(state, tree):
    from tars.runtime_context import turn_scratch

    same_turn = primary_scope_for_state(state) is not None
    receipt = primary_scope_receipt(tree, state.get("_current_turn_uid"))
    if receipt is None:
        state.pop("_primary_turn_scope", None)
        return
    from tars.agentic.primary.primary_constraints import latest_scope_operation, validated_records
    from tars.agentic.primary.primary_request_provenance import (
        instruction_source_kind,
        primary_instruction_history,
    )

    operation = latest_scope_operation(tree, tree.focused_root_id) or receipt.operation
    from tars.agentic.primary.continuation_blocker import prior_continuation_blocker

    root = tree.nodes.get(tree.focused_root_id)
    receipt_scope = receipt.operation.intake_transition or {}
    selected_scope = (
        receipt_scope.get("selected_scope")
        or (receipt_scope.get("question_option") or {}).get("scope")
    )
    blocker_context = (
        prior_continuation_blocker(
            state, turn_uid=receipt.operation.source.turn_id,
            user_text=next((item.user_text for item in tree.interpretations.values()
                            if item.source.turn_id == receipt.operation.source.turn_id), ""),
        )
        if root is not None and root.source.turn_id != receipt.operation.source.turn_id
        and selected_scope not in {"new_goal", "correction"} else {}
    )
    prior = primary_instruction_history(tree, operation, state)
    prior = [
        {**entry, "text": primary_instruction_text(tree, entry, state)}
        if index >= len(prior) - 8 else entry
        for index, entry in enumerate(prior)
    ]
    records = validated_records(
        (operation.intake_transition or {}).get("constraint_records"),
    )
    state["_primary_turn_scope"] = {
        **receipt.operation.intake_transition,
        **(operation.intake_transition or {}),
        "constraint_records": records,
        "constraint_source_kinds": {
            record["id"]: instruction_source_kind(tree, state, record.get("source_turn_uid"))
            for record in records or []
        },
        "root_id": tree.focused_root_id,
        "retained_settled_root": bool(
            receipt_scope.get("retained_settled_root") and root is not None
            and root.id == receipt_scope.get("root_id") and root.status in _TERMINAL
        ),
        "delivery_root_turn_uid": root.source.turn_id if root is not None else None,
        "prior_instructions": prior,
        "turn_uid": receipt.operation.source.turn_id,
        "turn_id": state.get("_current_turn_id"),
        "revision": tree.revision,
        "request_source_kind": instruction_source_kind(tree, state, receipt.operation.source.turn_id),
        "prior_continuation_blocker": blocker_context,
    }
    from tars.agentic.primary.primary_auto_completion import only_answers_can_deliver
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    if (root is not None and root.status not in _TERMINAL
            and root.source.turn_id != receipt.operation.source.turn_id
            and only_answers_can_deliver(root, state)):
        state["_primary_turn_scope"]["unanswered_request"] = root.outcome
    selection = selected_pr_work(state)
    profile = state.get("_pr_review_execution")
    restored_review = (
        selection is not None and selection.get("review_active")
        and isinstance(profile, dict) and profile.get("turn_id") == state.get("_current_turn_id")
        and profile.get("pr_reference") == selection["reference"]
    )
    if restored_review:
        state["_review_task"] = True
    for key in ("_semantic_transition", "_conversation_transition",
                "_conversation_transition_error",
                "_review_task", "_pr_review_execution",
                "_objective_answer_only_pending_turn_uid",
                ):
        if (same_turn or restored_review) and key in {
            "_review_task", "_pr_review_execution",
        }:
            continue
        state.pop(key, None)
    turn_scratch(state).pop("_objective_control_only_turn_uid", None)


def format_primary_scope_record(state):
    """The current request's changing record, sent as conversation input.

    It changes whenever the committed revision or restrictions change. Keeping it
    out of the instructions keeps the instructions identical across a turn's steps,
    so each step reuses the provider's cached prompt prefix.
    """
    scope = primary_scope_for_state(state)
    if scope is None:
        return ""
    prior = scope.get("prior_instructions") or []
    recent = []
    indices = set(range(max(0, len(prior) - 8), len(prior)))
    legacy = []
    if not scope.get("constraints_selected") and scope.get("constraint_records") is None:
        for index, entry in enumerate(prior):
            if entry.get("scope") == "historical":
                text = str(entry.get("text") or "")
                legacy.append([index, text[:600], max(0, len(text) - 600)])
                indices.discard(index)
    for index in sorted(indices):
        entry = prior[index]
        text = str(entry.get("text") or entry.get("excerpt") or "")
        recent.append({
            **entry, "index": index, "text": text[:600],
            "text_omitted_chars": max(0, len(text) - 600),
        })
    from tars.agentic.pull_requests.delivery_context import delivery_context
    records = [{
        **record,
        "verified_source_kind": (scope.get("constraint_source_kinds") or {}).get(
            record["id"], "recorded_instruction",
        ),
    } for record in scope.get("constraint_records") or []]

    payload = {
        "turn_uid": scope["turn_uid"],
        "source_id": "current",
        "source_kind": scope.get("request_source_kind", "recorded_instruction"),
        "committed_revision": scope.get("revision"),
        "selected_question_option": scope.get("question_option"),
        "selected_relationship": scope.get("selected_scope")
        or (scope.get("question_option") or {}).get("scope"),
        "previous_step_id": scope.get("previous_step_id"),
        "retained_work": scope.get("retained_work", False),
        "retained_settled_root": scope.get("retained_settled_root", False),
        "prior_instructions": recent,
        "legacy_instructions": legacy,
        "legacy_source_reference": "prior:<index>",
        "prior_instructions_omitted": len(prior) - len(indices) - len(legacy),
        "current_constraints": records,
        "constraints_selected": scope.get("constraints_selected", False),
        "prior_continuation_blocker": scope.get("prior_continuation_blocker") or None,
        "delivery_context": delivery_context(state),
    }
    if scope.get("unanswered_request"):
        payload["unanswered_request"] = {
            "text": scope["unanswered_request"],
            "closing": "If your final answer delivers this earlier request, set execution_scope to "
                       "goal, even for a short answer. If it only responds to the new message, "
                       "leave this request open.",
        }
    return (
        "Current user request record; supersedes earlier request records.\n"
        + json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    )


def format_primary_scope(state):
    if primary_scope_for_state(state) is None:
        return ""
    return (
        "\n<current_user_request>\nThe latest user message is the current task. "
        "Selected work is retained context, not an interpretation of the new message. "
        "The root request and later direct corrections govern delivery. A selected "
        "experiment authorizes that step, not switching the agreed behavior. If its result "
        "suggests a different user-visible outcome, contrast the choices before adopting it. "
        "Continue, refine, or replace it using the latest request; do not turn every "
        "message into a task. If retained_settled_root is true, no work is selected "
        "for this request. For an answer or a standing preference alone, leave "
        "work_selection null and keep the settled objective. For newly authorized "
        "execution, create a root and select concrete work before executing. "
        "Preserve applicable user restrictions. Record changed "
        "restrictions with set_user_constraints or terminal constraint_selection when "
        "needed; no empty declaration is required before execution. Existing restrictions "
        "remain until you explicitly retire them. Correct a mistaken or expired "
        "restriction with its ID and retirement_reason; preserve still-applicable user "
        "limits. source_kind and verified_source_kind are admission provenance, not the "
        "prior model's interpretation. current quotes the actual user message, not the "
        "selected question option. A rejected update leaves committed_revision unchanged; "
        "never increment it speculatively. Repair the goal, restrictions and selected "
        "work together when needed. A selected proposal's limits belong to its "
        "work; widening their lifetime requires a current direct user quote. "
        "Task handovers describe prior state, not restrictions that override a newer "
        "direct user instruction. Check changed conditions before revisiting a "
        "blocked approach. Continue authorized required work; hand off a completed bounded "
        "request without inventing a successor. GetObjectiveConstraint retrieves omitted sources. "
        "The latest developer message headed \"Current user request record\" holds this "
        "request's fields.\n</current_user_request>\n"
    )


def primary_instruction_text(tree, entry, state=None):
    if isinstance(entry.get("text"), str):
        return entry["text"]
    source = entry.get("source_turn_uid")
    item = next((item for item in tree.interpretations.values()
                 if item.source.turn_id == source), None)
    if item is None:
        from tars.turn_steering import retained_user_records

        users = [user for user in retained_user_records(state or {})
                 if isinstance(user, dict) and user.get("role") == "user"
                 and user.get("turn_uid") == source]
        if len(users) == 1 and isinstance(users[0].get("content"), str):
            return users[0]["content"]
        raise ObjectiveRuntimeError("missing_turn_record", "instruction source unavailable")
    return item.user_text


def primary_posture(state):
    from tars.agentic.model.task_posture import TaskPosture, default_reasoning_effort
    from tars.agentic.objective.conversation_transition import ConversationTransitionOut

    posture = TaskPosture(
        task_size="standard", reasoning_effort=default_reasoning_effort(),
        chat_mode=str(state.get("_mode") or state.get("chat_mode") or "execute"),
        objective_update="preserve_main",
        conversation_transition=ConversationTransitionOut(
            intent="continuation", objective_update="preserve_main",
        ),
    )
    state["_task_posture"] = {
        "task_size": posture.task_size, "reasoning_effort": posture.reasoning_effort,
        "chat_mode": posture.chat_mode, "objective_update": posture.objective_update,
    }
    return posture
