"""Reconcile terminal turns whose objective intake never settled."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_intake_cache import commit_or_adopt_intake
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import Operation, RecordTurn, ResolveInterpretation

_ABANDONED_REASON = "The original turn ended before its interpretation settled"


def _terminal_user_text(state, source_uid, current_uid):
    records = [
        turn for turn in state.get("turns") or []
        if isinstance(turn, dict) and turn.get("turn_uid") == source_uid
    ]
    if len(records) != 1 or records[0].get("status") not in {"failed", "interrupted"}:
        return None
    users = [
        entry for entry in state.get("history") or []
        if isinstance(entry, dict) and entry.get("role") == "user"
    ]
    originals = [index for index, entry in enumerate(users) if entry.get("turn_uid") == source_uid]
    current = [index for index, entry in enumerate(users) if entry.get("turn_uid") == current_uid]
    if len(originals) != 1 or len(current) != 1 or originals[0] >= current[0]:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "original abandoned turn record mismatched",
        )
    text = users[originals[0]].get("content")
    if not isinstance(text, str):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "original abandoned turn record mismatched",
        )
    return text


def recover_abandoned_checkpoint(state, storage, runtime, checkpoint, current_uid):
    """Recover only a terminal turn's recorded intake or our own cleanup operation."""
    pending = checkpoint.pending
    operation = pending.operation
    if operation.source.call_id is not None or pending.tool_call is not None:
        return False
    action = operation.action
    if isinstance(action, RecordTurn):
        from tars.agentic.primary.primary_request_provenance import primary_record_operation

        key = sha256(json.dumps(
            [operation.session_id, operation.source.turn_id],
        ).encode()).hexdigest()
        if (operation.id != f"intake:{key}" or action.interpretation_id != f"turn:{key}"
                or operation.intake_transition is not None
                and not primary_record_operation(operation)):
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "abandoned intake identity mismatched",
            )
        text = _terminal_user_text(state, operation.source.turn_id, current_uid)
        if text is None:
            return False
        if text != action.user_text:
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "original abandoned turn record mismatched",
            )
    elif isinstance(action, ResolveInterpretation):
        if (action.resolution != "needs_clarification"
                or action.revision is not None or action.changes
                or action.superseded_interpretation_ids
                or operation.intake_transition is not None):
            return False
        tree = storage.store.load(operation.session_id)
        item = tree.interpretations.get(action.interpretation_id) if tree is not None else None
        if (item is None or item.source != operation.source
                or operation.id != f"interpret:{item.id}:{operation.expected_revision}"):
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "abandoned settlement identity mismatched",
            )
        text = _terminal_user_text(state, item.source.turn_id, current_uid)
        if text is None:
            return False
        if text != item.user_text:
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "original abandoned turn record mismatched",
            )
    else:
        return False
    runtime.resume(ValidationContext(source_turn_id=operation.source.turn_id))
    return True


def settle_abandoned_intakes(state, runtime, turn_id):
    """Keep abandoned requests visible without blocking the new turn as pending."""
    tree = runtime.resume()
    for item in list(tree.interpretations.values()):
        if item.status != "pending" or item.source.turn_id == turn_id:
            continue
        text = _terminal_user_text(state, item.source.turn_id, turn_id)
        if text is None:
            continue
        if text != item.user_text:
            raise ObjectiveRuntimeError(
                "pending_checkpoint", "original abandoned turn record mismatched",
            )
        operation = Operation(
            session_id=tree.session_id,
            id=f"interpret:{item.id}:{tree.revision}",
            expected_revision=tree.revision,
            source=item.source,
            action=ResolveInterpretation(
                interpretation_id=item.id,
                resolution="needs_clarification",
                error_ref=_ABANDONED_REASON,
            ),
        )
        tree, _ = commit_or_adopt_intake(
            runtime, tree, item, operation,
            ValidationContext(source_turn_id=item.source.turn_id),
        )
    return tree
