"""Turn and tool admission against committed Objective Tree state."""
from __future__ import annotations

from tars.agentic.objective.objective_intake_cache import publish_objective_focus
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.runtime_context import turn_scratch


def require_objective_control(state):
    """Settled intake admits model/control selection, not ordinary executable tools."""
    from tars.agentic.objective.objective_storage import storage_for_state

    storage = storage_for_state(state)
    if storage is None:
        return
    from tars.agentic.objective.objective_result_fence import require_delegation
    from tars.agentic.pull_requests.delivery_execution import require_no_pending_delivery

    require_delegation(state)
    sid = state.get("session_id") or state.get("id")
    require_no_pending_delivery(storage, sid)
    tree = storage.runtime(sid).resume()
    current_applied = any(
        entry.source.turn_id == state.get("_current_turn_uid") and entry.status == "applied"
        for entry in tree.interpretations.values()
    )
    if (not (current_applied and (tree.mutation_allowed or tree.has_deferred_successor(
            state.get("_current_turn_uid"))))
            and not pending_answer_only_turn(state, tree)):
        raise ObjectiveRuntimeError("pending_interpretation", "resolve incoming turns first")
    publish_objective_focus(state, tree)


def pending_answer_only_turn(state, tree):
    if tree.mutation_allowed or tree.focused_root_id not in tree.nodes:
        return False
    turn_uid = state.get("_current_turn_uid")
    if not isinstance(turn_uid, str) or not turn_uid or (
        turn_scratch(state).get("_answer_only_tools_requested") is not None
        and turn_scratch(state).get("_answer_only_tools_requested") == state.get("_current_turn_id")
    ):
        return False
    items = [item for item in tree.interpretations.values()
             if item.source.turn_id == turn_uid and item.status == "applied"]
    if len(items) != 1:
        return False
    records = [entry for entry in state.get("history", [])
               if isinstance(entry, dict) and entry.get("role") == "user"
               and entry.get("turn_uid") == turn_uid]
    if len(records) != 1 or records[0].get("content") != items[0].user_text:
        return False
    return any(
        receipt.operation.source.turn_id == turn_uid
        and receipt.operation.intake_transition is not None
        and receipt.operation.intake_transition.get("answer_only") is True
        and receipt.operation.intake_transition.get("objective_update") == "preserve_main"
        for receipt in tree.history
    )


def answer_only_scope(state, tree):
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if primary_scope_for_state(state):
        return False
    from tars.agentic.objective.conversation_transition import (
        answer_only_for_current_user,
        transition_for_current_user,
    )

    user_text = str(state.get("_current_user_text") or state.get("user_text") or "")
    transition = transition_for_current_user(state, user_text)
    turn_uid = state.get("_current_turn_uid")
    return bool(transition and transition.answer_only) or answer_only_for_current_user(
        state, user_text,
    ) or any(
        receipt.operation.source.turn_id == turn_uid
        and receipt.operation.source.call_id is None
        and (receipt.operation.intake_transition or {}).get("answer_only") is True
        for receipt in reversed(tree.history)
    )


def require_objective_execution(state, *, tool_names=(), tool_calls=()):
    from tars.agentic.objective.objective_storage import storage_for_state

    storage = storage_for_state(state)
    if storage is not None:
        sid = state.get("session_id") or state.get("id")
        from tars.agentic.objective.objective_result_fence import require_delegation
        from tars.agentic.pull_requests.delivery_execution import require_no_pending_delivery

        require_delegation(state)
        require_no_pending_delivery(storage, sid)
        from tars.agentic.objective.objective_runtime import observation_tools_for_state
        from tars.agentic.objective.objective_tool import (
            control_only_root_receipt,
            tree_controls_read_only,
        )

        tree = storage.runtime(sid).resume()
        if state.get("_executing_approved_pending_batch"):
            publish_objective_focus(state, tree)
            return
        if (state.get("_objective_delegation") or {}).get("primary_authority") is not None:
            if tree_controls_read_only(state) and any(
                name not in observation_tools_for_state(state) for name in tool_names
            ):
                raise ObjectiveRuntimeError("restricted_tool", "read-only delegation")
            return
        if answer_only_scope(state, tree) and any(
            name not in observation_tools_for_state(state) for name in tool_names
        ):
            raise ObjectiveRuntimeError(
                "restricted_tool", "answer-only work permits observation and root reconciliation, "
                "not executable tools",
            )
        if (tool_names and control_only_root_receipt(
                tree, state.get("_current_turn_uid")) is not None):
            raise ObjectiveRuntimeError(
                "restricted_tool", "the scope update is committed; report the updated "
                "scope and next action. External work requires a later user turn",
            )
        observation_only = bool(tool_names) and all(
            name in observation_tools_for_state(state) for name in tool_names
        )
        if (observation_only and "RequestToolPack" not in tool_names
                and pending_answer_only_turn(state, tree)):
            publish_objective_focus(state, tree)
            return
        from tars.agentic.objective.objective_delivery_criteria import is_delivery_head_check

        delivery_observation = (not tree_controls_read_only(state) and bool(tool_calls)
                                and all(call[1] in observation_tools_for_state(state)
                                        or is_delivery_head_check(call)
                                        for call in tool_calls))
        if tree.has_deferred_successor(state.get("_current_turn_uid")):
            if tool_names and all(name in {
                "AskQuestion", "GetObjectiveConstraint", "ListInvocationEvidence",
            } for name in tool_names):
                publish_objective_focus(state, tree)
                return
            raise ObjectiveRuntimeError(
                "restricted_tool", "commit the user-authorized successor objective "
                "before executing previous work; ask for clarification if needed",
            )
        if tree_controls_read_only(state) or observation_only or delivery_observation:
            allowed = observation_tools_for_state(state)
            if not tool_names or (not delivery_observation
                                  and any(name not in allowed for name in tool_names)):
                raise ObjectiveRuntimeError(
                    "restricted_tool", "read-only work permits observation tools only",
                )
            tree = storage.runtime(sid).require_observation_state()
        else:
            tree = storage.runtime(sid).require_execution_state()
        if (tool_names and control_only_root_receipt(
            tree, state.get("_current_turn_uid"),
        ) is not None):
            raise ObjectiveRuntimeError(
                "restricted_tool", "the scope update is committed; report the updated "
                "scope and next action. External work requires a later user turn",
            )
        publish_objective_focus(state, tree)

