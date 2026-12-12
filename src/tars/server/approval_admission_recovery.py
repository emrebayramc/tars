"""Restore a staged approval only if its worker never recorded startup."""
from __future__ import annotations

from typing import Any

from tars.server.turn_journal import has_terminal_assistant_message

UNSTARTED_APPROVAL = "_unstarted_approval"
RETRY_MANIFESTS = "_approval_retry_manifests"
APPROVAL_STARTED_UID = "approval_started_uid"
_SOURCE_FIELDS = (
    "_current_turn_id", "_current_turn_uid", "_turn_token", "_turn_counter",
    "_pending_plan", "_approved_plan", "_pending_questions", "_pending_questions_preamble",
    "_pending_question_turn_id", "working_dir", "repository_id", "_turn_working_dir",
    "_turn_repository_id", "user_text", "user_text_norm", "_client_model_resume_support",
)


def unstarted_approval_uid(state: dict[str, Any]) -> str | None:
    record = state.get(UNSTARTED_APPROVAL)
    uid = record.get("admitted_uid") if isinstance(record, dict) else None
    return uid if isinstance(uid, str) and uid == state.get("_current_turn_uid") else None


def staged_approval_recovery_record(
    state: dict[str, Any], admitted_uid: str, owner_id: str,
) -> dict[str, Any]:
    from tars.execution_approval import pending_approval_digests

    source_id = state.get("_current_turn_id")
    source_turn = next(
        (turn for turn in reversed(state.get("turns") or []) if turn.get("turn_id") == source_id),
        None,
    )
    return {
        "admitted_uid": admitted_uid,
        "source": {key: state[key] for key in _SOURCE_FIELDS if key in state},
        "source_turn": source_turn,
        "manifests": pending_approval_digests(state, owner_id=owner_id),
    }


def restore_unstarted_approval(state: dict[str, Any]) -> bool:
    """Reopen the original card without replaying or granting any execution."""
    uid = unstarted_approval_uid(state)
    record = state.pop(UNSTARTED_APPROVAL, None)
    if record is None:
        return False
    turn_id = state.get("_current_turn_id")
    if (
        uid is None or state.get("_turn_in_flight") or not isinstance(turn_id, int)
        or has_terminal_assistant_message(state, turn_id)
    ):
        return True
    source = record.get("source")
    if not isinstance(source, dict):
        return True
    source_uid = source.get("_current_turn_uid")
    source_id = source.get("_current_turn_id")
    if not isinstance(source_uid, str) or not isinstance(source_id, int) or source_id >= turn_id:
        return True
    source_turn = record.get("source_turn")
    state["turns"] = [
        source_turn if isinstance(source_turn, dict) and turn.get("turn_uid") == source_uid else turn
        for turn in (state.get("turns") or []) if turn.get("turn_uid") != uid
    ]
    state["history"] = [
        message for message in (state.get("history") or [])
        if not isinstance(message, dict) or message.get("turn_uid") != uid
    ]
    for key in _SOURCE_FIELDS:
        if key in source:
            state[key] = source[key]
        else:
            state.pop(key, None)
    if record.get("manifests"):
        state[RETRY_MANIFESTS] = record["manifests"]
    return True
