"""Discover durable journals independently of session JSON and recover under ownership."""
from __future__ import annotations

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import RecordTurn
from tars.agentic.objective.objective_storage import objective_authority, storage_for_state


def discover_objective_sessions(ctx) -> set[str]:
    storage = ctx.objective_storage
    if storage is None:
        return set()
    try:
        sessions = set(storage.checkpoints.discover_pending_sessions())
        if storage.deliveries is not None:
            sessions.update(storage.deliveries.discover_pending_sessions())
    except Exception as exc:
        # A partial scan cannot authorize sessions omitted from discovery.
        ctx.objective_storage_error = f"objective checkpoint discovery failed: {exc}"
        raise
    ctx.objective_storage_error = None
    return sessions


def retry_original_interpretation(state, turn_uid, user_text):
    """Explicit owner-locked retry; never restore arbitrary historical model context."""
    storage = storage_for_state(state)
    if storage is None:
        raise ObjectiveRuntimeError("storage_disabled", "Objective Tree storage is disabled")
    with objective_authority(state, storage) as authority:
        if state.get("_current_turn_uid") != turn_uid:
            raise ObjectiveRuntimeError(
                "missing_turn_record", "retry needs the current original turn",
            )
        sid = state.get("session_id") or state.get("id")
        from tars.agentic.pull_requests.delivery_execution import require_no_pending_delivery

        # Do not reconcile an uncertain external delivery from an interpretation retry.
        require_no_pending_delivery(storage, sid)
        # Reconcile uncertain tree commits before new interpretation; no tool replay.
        resume_objective_session(state, resolve_pending=False)
        tree = storage.runtime(sid).resume()
        users = [entry for entry in state.get("history", []) if isinstance(entry, dict)
                 and entry.get("role") == "user"]
        items = [item for item in tree.interpretations.values() if item.source.turn_id == turn_uid]
        from tars.agentic.primary.primary_request_provenance import (
            primary_source_record,
            recorded_primary_request,
        )

        if not (recorded_primary_request(tree, turn_uid)
                or primary_source_record(state, turn_uid)):
            # Legacy semantic intake was removed; its turns are answered by a new message.
            raise ObjectiveRuntimeError(
                "pending_interpretation", "this turn predates primary admission; "
                "send the request again",
            )
        eligible = not items or (
            len(items) == 1 and items[0].status in {"pending", "needs_clarification"}
            and items[0].user_text == user_text
        )
        if (
            not isinstance(turn_uid, str) or not isinstance(user_text, str)
            or state.get("_current_turn_uid") != turn_uid
            or not eligible or not users
            or users[-1].get("turn_uid") != turn_uid or users[-1].get("content") != user_text
            or len([entry for entry in users if entry.get("turn_uid") == turn_uid]) != 1
        ):
            raise ObjectiveRuntimeError(
                "missing_turn_record", "retry needs the exact current original turn",
            )
        if any(state.get(key) for key in (
            "_tool_calls_pending", "_pending_batch", "pending_tool", "_pending_messages",
            "_recovery_resume_active", "_running_turn_id", "_active_turn_slots",
        )):
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "reconcile outstanding work before retry",
            )
    from tars.agentic.objective.objective_storage import record_primary_user_turn

    committed = record_primary_user_turn(state, user_text, record_source=False)
    with objective_authority(state, storage, authority):
        if (not committed.mutation_allowed
                and not committed.has_deferred_successor(turn_uid)):
            checkpoint = state.get("_session_checkpoint")
            if callable(checkpoint):
                checkpoint()
            raise ObjectiveRuntimeError(
                "pending_interpretation", "the objective remains unresolved; clarify the goal",
            )
        if state.get("_objective_recovery_pending"):
            state["_turn_in_flight"] = False
            state.pop("_pending_user_text", None)
        state.pop("_objective_recovery_pending", None)
        checkpoint = state.get("_session_checkpoint")
        if callable(checkpoint):
            checkpoint()
        return committed


def _resume_checkpoint(state, storage, sid):
    """Reconcile durable receipts while the caller holds lifecycle authority."""
    from tars.agentic.pull_requests.tree_pr_delivery import recover_delivery

    recover_delivery(state, storage, sid)
    checkpoint = storage.checkpoints.load(sid)
    context = None
    if checkpoint is not None and checkpoint.pending.phase != "settled":
        operation = checkpoint.pending.operation
        if not isinstance(operation.action, RecordTurn):
            from tars.agentic.objective.objective_interpretation_recovery import (
                interpretation_recovery_context,
            )

            tree = storage.store.load(sid)
            if tree is None:
                raise ObjectiveRuntimeError("pending_checkpoint", "semantic tree is unavailable")
            if operation.source.call_id is not None:
                from tars.agentic.objective.objective_tool import mutation_recovery_context

                context = mutation_recovery_context(
                    state, tree, operation, checkpoint.pending.tool_call,
                )
            else:
                context = interpretation_recovery_context(state, tree, operation)
        elif operation.source.call_id is not None:
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "trusted operation recovery is unavailable",
            )
        else:
            matches = [
                entry for entry in state.get("history", [])
                if isinstance(entry, dict) and entry.get("role") == "user"
                and entry.get("turn_uid") == operation.source.turn_id
            ]
            if len(matches) != 1 or matches[0].get("content") != operation.action.user_text:
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "original user record is unavailable or mismatched",
                )
            context = ValidationContext(source_turn_id=operation.source.turn_id)
    runtime = storage.runtime(sid)
    committed = runtime.resume(context)
    state["_objective_revision"] = committed.revision
    return runtime, committed


def resume_objective_session(state, *, resolve_pending=True) -> None:
    storage = storage_for_state(state)
    if storage is None:
        return
    with objective_authority(state, storage) as authority:
        sid = state.get("session_id") or state.get("id")
        if not isinstance(sid, str) or not sid.strip():
            raise ObjectiveRuntimeError(
                "missing_session_identity", "recovery needs session identity",
            )
        runtime, committed = _resume_checkpoint(state, storage, sid)
    from tars.agentic.objective.objective_admission import pending_answer_only_turn
    from tars.agentic.objective.objective_intake_cache import publish_objective_focus
    from tars.agentic.primary.primary_request_provenance import primary_source_record
    from tars.agentic.primary.primary_turn_scope import primary_scope_receipt

    original = primary_source_record(state, state.get("_current_turn_uid"))
    if (resolve_pending and original is not None
            and primary_scope_receipt(committed, original["turn_uid"]) is None):
        from tars.agentic.objective.objective_storage import record_primary_user_turn

        committed = record_primary_user_turn(state, original["content"], record_source=False)

    for item in committed.interpretations.values():
        if item.status != "pending" or not resolve_pending:
            continue
        with objective_authority(state, storage, authority):
            records = [
                entry for entry in state.get("history", [])
                if isinstance(entry, dict) and entry.get("role") == "user"
                and entry.get("turn_uid") == item.source.turn_id
            ]
            if len(records) != 1 or records[0].get("content") != item.user_text:
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "original semantic turn record mismatched",
                )
            # Never classify an old pending turn using a newer turn's model context.
            if state.get("_current_turn_uid") != item.source.turn_id:
                raise ObjectiveRuntimeError(
                    "pending_interpretation", "restore the pending turn context first",
                )
        from tars.agentic.primary.primary_request_provenance import recorded_primary_request

        if recorded_primary_request(committed, item.source.turn_id):
            from tars.agentic.objective.objective_storage import record_primary_user_turn

            committed = record_primary_user_turn(state, item.user_text, record_source=False)
        else:
            # Legacy semantic intake was removed; settle the turn for a new message.
            _settle_legacy_pending_turn(state, storage, item)
    with objective_authority(state, storage, authority):
        committed = runtime.resume()
        from tars.agentic.objective.objective_selected_action import restore_selected_action

        restore_selected_action(state, committed)
        if pending_answer_only_turn(state, committed):
            state["_objective_answer_only_pending_turn_uid"] = state["_current_turn_uid"]
        else:
            state.pop("_objective_answer_only_pending_turn_uid", None)
        publish_objective_focus(state, committed)


def _settle_legacy_pending_turn(state, storage, item) -> None:
    """Close a pre-primary pending turn explicitly instead of classifying it."""
    from tars.agentic.objective.objective_intake_cache import commit_or_adopt_intake
    from tars.agentic.objective.objective_state import Operation, ResolveInterpretation

    sid = state.get("session_id") or state.get("id")
    with objective_authority(state, storage):
        runtime = storage.runtime(sid)
        tree = runtime.resume()
        operation = Operation(
            session_id=sid, id=f"interpret:{item.id}:{tree.revision}",
            expected_revision=tree.revision, source=item.source,
            action=ResolveInterpretation(
                interpretation_id=item.id, resolution="needs_clarification",
                error_ref="Legacy semantic intake is unavailable; send the request again",
            ),
        )
        commit_or_adopt_intake(
            runtime, tree, item, operation,
            ValidationContext(source_turn_id=item.source.turn_id),
        )


def _defer_pending_turns_for_new_message(state, storage) -> None:
    """Settle pending intake without inferring superseded user intent."""
    from tars.agentic.objective.objective_intake_cache import commit_or_adopt_intake
    from tars.agentic.objective.objective_state import Operation, ResolveInterpretation

    sid = state.get("session_id") or state.get("id")
    with objective_authority(state, storage):
        runtime = storage.runtime(sid)
        tree = runtime.resume()
        users = [entry for entry in state.get("history", [])
                 if isinstance(entry, dict) and entry.get("role") == "user"]
        pending = [item for item in tree.interpretations.values()
                   if item.status == "pending"]
        for item in pending:
            originals = [entry for entry in users
                         if entry.get("turn_uid") == item.source.turn_id]
            if len(originals) != 1 or originals[0].get("content") != item.user_text:
                raise ObjectiveRuntimeError("pending_checkpoint", "original user turn mismatched")
            if users[-1] is originals[0]:
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "new user turn has not been recorded",
                )
        for item in pending:
            operation = Operation(
                session_id=sid, id=f"interpret:{item.id}:{tree.revision}",
                expected_revision=tree.revision, source=item.source,
                action=ResolveInterpretation(
                    interpretation_id=item.id, resolution="needs_clarification",
                    error_ref="Original turn was superseded by a new user message",
                ),
            )
            tree, _ = commit_or_adopt_intake(
                runtime, tree, item, operation,
                ValidationContext(source_turn_id=item.source.turn_id),
            )


def objective_recovery_storage(state):
    """Check whether a new turn can safely take over recovery."""
    if state.get("_recovery_resume_active"):
        raise ObjectiveRuntimeError("pending_checkpoint", "objective recovery is still active")
    if state.get("_tool_calls_pending"):
        raise ObjectiveRuntimeError(
            "pending_checkpoint",
            "Remote tool results have no live owner; their execution outcome is unknown.",
        )
    if state.get("_pending_batch") and not isinstance(state.get("pending_tool"), dict):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "A pending tool batch has no approval owner.",
        )
    storage = storage_for_state(state)
    if storage is None:
        raise ObjectiveRuntimeError("storage_disabled", "Objective Tree storage is disabled")
    return storage


def reconcile_idle_objective(state) -> bool:
    """Publish committed focus before an idle session becomes available."""
    state["_objective_recovery_pending"] = True
    if state.get("_tool_calls_pending"):
        from tars.server.restart_resume_recovery import capture_idle_remote_batch

        capture_idle_remote_batch(state)
        return False
    resume_objective_session(state, resolve_pending=False)
    return True


def recover_objective_before_new_turn(state) -> None:
    """Clear a failed restart latch only after authoritative reconciliation."""
    if not state.get("_objective_recovery_pending"):
        return
    storage = objective_recovery_storage(state)
    resume_objective_session(state, resolve_pending=False)
    _defer_pending_turns_for_new_message(state, storage)
    resume_objective_session(state, resolve_pending=False)
    sid = state.get("session_id") or state.get("id")
    tree = storage.runtime(sid).resume()
    if any(item.status == "pending" for item in tree.interpretations.values()):
        raise ObjectiveRuntimeError(
            "pending_interpretation", "the original pending objective turn could not be resolved",
        )
    state.pop("_objective_recovery_pending", None)
    state["_turn_in_flight"] = False
    state.pop("_pending_user_text", None)
