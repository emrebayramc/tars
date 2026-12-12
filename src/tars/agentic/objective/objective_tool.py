"""Server-side tree controls and exact-call-bound checkpoint recovery."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_checkpoint import ObjectiveToolCall
from tars.agentic.objective.objective_intake_cache import publish_objective_focus
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import Source
from tars.agentic.objective.objective_storage import storage_for_state
from tars.agentic.objective.objective_tool_contract import (
    Checklist,
    CreateChild,
    CreateRoot,
    Focus,
    ReconcileRoot,
    RetireChild,
    SetUserConstraints,
    TreeUpdate,
)
from tars.runtime_context import turn_scratch


def _trusted_turn(state, tree, turn_id):
    records = state.get("history", [])
    if "_objective_delegation" in state:
        from tars.agentic.objective.objective_result_fence import require_delegation

        require_delegation(state)
        records = [state["_objective_delegation"]["user_record"]]
    users = [
        entry for entry in records
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    items = [item for item in tree.interpretations.values() if item.source.turn_id == turn_id]
    if len(users) != 1 or len(items) != 1 or users[0].get("content") != items[0].user_text:
        raise ObjectiveRuntimeError("missing_turn_record", "original tool turn is unavailable")
    if items[0].status != "applied":
        raise ObjectiveRuntimeError("pending_interpretation", "resolve the originating turn first")


def _restrict_scope(update, tree, source=None):
    parents = {key: node.parent_id for key, node in tree.nodes.items()}
    root_id = tree.focused_root_id
    roots = [action for action in update.actions if isinstance(action, CreateRoot)]
    focuses = [action for action in update.actions if isinstance(action, Focus)]
    plan = [action for action in update.actions if not isinstance(action, SetUserConstraints)]
    if roots:
        if (len(roots) != 1 or plan[0] is not roots[0]
                or len(focuses) != 1 or plan[-1] is not focuses[0]
                or focuses[0].root_id != roots[0].id
                or focuses[0].active_node_id == roots[0].id):
            raise ValueError("create_root must precede work and focus the new root last")
        if focuses[0].active_node_id is None and len(plan) != 2:
            raise ValueError("a control-only successor cannot create executable work")

    def current_root(node_id):
        seen = set()
        while node_id in parents and node_id not in seen:
            seen.add(node_id)
            parent = parents[node_id]
            if parent is None:
                return node_id == root_id
            node_id = parent
        return False

    for action in update.actions:
        if isinstance(action, SetUserConstraints):
            continue
        if isinstance(action, CreateRoot):
            parents[action.id] = None
            root_id = action.id
        elif isinstance(action, CreateChild):
            if not current_root(action.parent_id):
                raise ValueError("child must belong to the focused root")
            parents[action.id] = action.parent_id
        elif isinstance(action, ReconcileRoot):
            if action.root_id != root_id:
                raise ValueError("reconciliation must revise the focused root")
        elif isinstance(action, (Focus, Checklist)):
            if action.root_id != root_id:
                raise ValueError("switching roots is not supported")
            node_ids = action.node_ids if isinstance(action, Checklist) else (
                [action.active_node_id] if action.active_node_id is not None else []
            )
            if not all(current_root(node_id) for node_id in node_ids):
                raise ValueError("selected work must belong to the focused root")
        elif (isinstance(action, RetireChild) and action.node_id not in parents
              and source is not None and any(
                  receipt.operation.source == source
                  and any(
                      TreeUpdate.model_validate(payload) == update
                      for key in ("retire_node", "primary_update")
                      if (payload := (receipt.operation.intake_transition or {}).get(key))
                      is not None
                  ) for receipt in tree.history)):
            continue
        elif not current_root(action.node_id):
            raise ValueError("transition must belong to the focused root")


def tree_controls_read_only(state):
    return bool(state.get("_review_task")) or (
        state.get("_mode", state.get("chat_mode", "execute")) in {"plan", "investigate"}
    )


def control_only_root_receipt(tree, turn_id):
    from tars.agentic.primary.primary_turn_scope import primary_scope_receipt

    if primary_scope_receipt(tree, turn_id) is not None:
        return None
    return next((receipt for receipt in reversed(tree.history)
                 if receipt.operation.source.turn_id == turn_id
                 and any((receipt.operation.intake_transition or {}).get(flag) is True
                         for flag in ("control_only_successor", "control_only_reconciliation"))),
                None)


def require_objective_mutation(state, *, call_id=None, successor=False, source_scope=False):
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    scope_only = (source_scope and state is not None
                  and primary_scope_for_state(state) is not None
                  and state.get("_objective_delegation") is None)
    if state is None or tree_controls_read_only(state) and not scope_only:
        raise ObjectiveRuntimeError(
            "restricted_tool", "tree mutation is unavailable in read-only work",
        )
    storage = storage_for_state(state)
    if storage is None:
        raise ObjectiveRuntimeError("storage_disabled", "Objective Tree storage is disabled")
    sid = state.get("session_id") or state.get("id")
    from tars.agentic.pull_requests.delivery_execution import require_no_pending_delivery

    require_no_pending_delivery(storage, sid)
    tree = storage.runtime(sid).resume()
    if tree.has_deferred_successor(state.get("_current_turn_uid")):
        if not successor:
            raise ObjectiveRuntimeError(
                "restricted_tool", "commit the successor root before changing previous work",
            )
    elif not tree.mutation_allowed:
        raise ObjectiveRuntimeError("pending_interpretation", "resolve incoming turns first")
    if tree.focused_root_id is None:
        raise ObjectiveRuntimeError("no_active_objective", "a committed root is required")
    receipt = control_only_root_receipt(tree, state.get("_current_turn_uid"))
    if receipt is not None and receipt.operation.source.call_id != call_id:
        raise ObjectiveRuntimeError(
            "restricted_tool", "the scope change is committed; report what changed "
            "and the next action. Further work requires a later user turn",
        )
    return storage, tree


def mutation_recovery_context(state, tree, operation, tool_call):
    """The journal's authenticated dispatch record supplies identity, not permissions."""
    if tool_call is not None and tool_call.name == "NewPrDelivery":
        from tars.agentic.pull_requests.delivery_completion import delivery_recovery_context

        return delivery_recovery_context(state, tree, operation, tool_call)
    if tool_call is None or tool_call.name != "UpdateObjectiveTree":
        raise ObjectiveRuntimeError("pending_checkpoint", "originating tool call is unavailable")
    source = Source(turn_id=tool_call.turn_id, call_id=tool_call.call_id)
    _trusted_turn(state, tree, source.turn_id)
    if (operation.intake_transition or {}).get("primary_scope_update") is True:
        from tars.agentic.primary.primary_turn_scope import publish_primary_scope

        publish_primary_scope(state, tree)
    try:
        update = TreeUpdate.model_validate(tool_call.arguments)
        from tars.agentic.objective.objective_acceptance import prepare_update

        applied = any(receipt.operation.id == operation.id for receipt in tree.history)
        expected, context = prepare_update(
            update, storage_for_state(state), tree, source, state,
            repair_recovery=applied, trusted_operation=operation,
        )
    except ValueError as exc:
        raise ObjectiveRuntimeError("pending_checkpoint", "invalid originating tool call") from exc
    if expected != operation:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "checkpoint differs from originating call",
        )
    if (not tree.mutation_allowed
            and not (tree.has_deferred_successor(source.turn_id)
                     and update.actions[0].kind == "create_root"
                     and (operation.intake_transition or {}).get("tool_root_verified") is True)):
        raise ObjectiveRuntimeError("pending_interpretation", "resolve incoming turns first")
    _restrict_scope(update, tree, source)
    return context


def execute_objective_update(args, state, call_id):
    update = TreeUpdate.model_validate(args)
    from tars.agentic.objective.objective_admission import answer_only_scope
    from tars.agentic.objective.objective_tool_contract import CreateRoot, ReconcileRoot, RetireChild

    storage, tree = require_objective_mutation(
        state, call_id=call_id, successor=update.actions[0].kind == "create_root",
        source_scope=update.source_scope_only,
    )
    answer_only = answer_only_scope(state, tree)
    if answer_only and not isinstance(update.actions[0], (ReconcileRoot, RetireChild)):
        if isinstance(update.actions[0], CreateRoot):
            raise ObjectiveRuntimeError(
                "restricted_tool", "answer-only work cannot create an objective",
            )
        raise ObjectiveRuntimeError(
            "restricted_tool", "answer-only turns may only reconcile or retire work",
        )
    uid = state.get("_current_turn_uid")
    if (
        not isinstance(uid, str) or not uid.strip()
        or not isinstance(call_id, str) or not call_id.strip()
    ):
        raise ObjectiveRuntimeError(
            "missing_turn_identity", "tool needs authenticated turn and call IDs",
        )
    _trusted_turn(state, tree, uid)
    boundary = turn_scratch(state).get("_delivery_boundary")
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if (isinstance(boundary, dict)
            and not primary_scope_for_state(state)
            and boundary.get("turn_id") == state.get("_current_turn_id")
            and boundary.get("phase") in {"push", "pr_create"}
            and any(action.kind in {"create_node", "create_root"}
                    for action in update.actions)):
        raise ObjectiveRuntimeError(
            "restricted_tool", "a push or PR was delivered in this turn; report its verified "
            "state and remaining work instead of opening another task",
        )
    source = Source(turn_id=uid, call_id=call_id)
    _restrict_scope(update, tree, source)
    from tars.agentic.objective.objective_acceptance import prepare_update

    try:
        operation, context = prepare_update(
            update, storage, tree, source, state, answer_only=answer_only,
        )
    except ObjectiveRuntimeError as error:
        from tars.agentic.objective.objective_work_view import ObjectiveContractError

        details = dict(error.details) if isinstance(error, ObjectiveContractError) else {}
        message = (
            json.loads(str(error))["message"]
            if isinstance(error, ObjectiveContractError) else str(error)
        )
        details.update(committed_revision=tree.revision, update_applied=False)
        raise ObjectiveContractError(error.status, message, **details) from error
    origin = ObjectiveToolCall(
        turn_id=uid, call_id=call_id, name="UpdateObjectiveTree", arguments=update.model_dump(),
    )
    committed = storage.runtime(tree.session_id).commit(
        operation, context, tool_call=origin,
    )
    publish_objective_focus(state, committed)
    receipt = next(item for item in committed.history if item.operation.id == operation.id)
    if control_only_root_receipt(committed, uid) is not None:
        turn_scratch(state)["_objective_control_only_turn_uid"] = uid
    return json.dumps({
        "revision": receipt.revision, "affected_node_ids": receipt.affected_node_ids,
    })


def execute_objective_batch(batch, cwd, on_progress, state):
    """Control-only batches are serial; mixed batches have no side effects."""
    if any(name != "UpdateObjectiveTree" for _, name, _ in batch):
        from tars.agentic.tools.tool_execution_status import server_nonexecuted_result

        return [
            server_nonexecuted_result(
                state, call_id,
                "BLOCKED: call Objective Tree mutations separately from execution tools.",
            )
            for call_id, _, _ in batch
        ]
    from tars.agentic.tools.tool_runtime import _execute_single_tool

    results = []
    for call_id, name, args in batch:
        if on_progress:
            on_progress("Updating Objective Tree")
        result = _execute_single_tool(call_id, name, args, cwd, state)
        results.append(result)
    return results
