"""Prepare the accepted user input before committing an IDE chat turn."""
from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Form
from pydantic import AfterValidator

from tars.execution_approval import bind_approval_transition, capture_approval_transition
from tars.server.chat_state import _apply_user_message
from tars.server.client_model_recovery import bind_client_model_connection
from tars.server.staged_approval_turn import StagedApprovalTurn

# Browsers and Node change every line break in a form field to \r\n.
MessageText = Annotated[str, Form(), AfterValidator(lambda text: text.replace("\r\n", "\n"))]


def prepare_chat_turn(
    state: dict[str, Any], text: str, attachments: list[dict[str, str]],
    *, owner_id: str, connection: dict[str, str] | None, staged: StagedApprovalTurn | None,
    question_answers: list[dict[str, Any]] | None = None, selected_next_action_source: str = "",
) -> tuple[str, str]:
    proof = capture_approval_transition(state, owner_id=owner_id, user_text=text) if staged is None else None
    _apply_user_message(
        state, text, attachments, internal=staged is not None, record_event=staged is None,
        question_answers=question_answers, selected_next_action_source=selected_next_action_source,
    )
    token = str(uuid.uuid4())
    state["_turn_token"] = token
    if staged is None:
        bind_approval_transition(state, proof)
    bind_client_model_connection(state, connection)
    return state["_current_turn_uid"], token
