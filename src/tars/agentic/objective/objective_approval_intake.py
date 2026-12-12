"""Settle a typed tool approval without reinterpreting the user's objective."""
from __future__ import annotations

from tars.agentic.objective.objective_state import Operation, ResolveInterpretation, Source


def approved_tool_intake(state, candidate, tree, item, turn_id):
    from tars.server.confirmation import approval_command_kind

    pending = state.get("pending_tool")
    batch = state.get("_pending_batch")
    pending_id = pending.get("id") if isinstance(pending, dict) else None
    if (approval_command_kind(item.user_text) != "tool"
            or not pending_id or not isinstance(batch, list)
            or not any(isinstance(call, (list, tuple)) and call
                       and call[0] == pending_id for call in batch)):
        return None

    from tars.agentic.objective.conversation_transition import (
        ConversationTransitionOut,
        persist_conversation_transition,
    )
    from tars.agentic.objective.task_model_classifier_payload import _evidence_fingerprint

    transition = ConversationTransitionOut(
        intent="continuation", objective_update="preserve_main",
        rationale="Approved pending tool execution; objective unchanged.",
    )
    persist_conversation_transition(
        candidate, transition, user_text=item.user_text,
        evidence_fingerprint=_evidence_fingerprint(item.user_text, candidate),
    )
    return Operation(
        session_id=tree.session_id, id=f"interpret:{item.id}:{tree.revision}",
        expected_revision=tree.revision, source=Source(turn_id=turn_id),
        action=ResolveInterpretation(interpretation_id=item.id, resolution="continuation"),
    )
