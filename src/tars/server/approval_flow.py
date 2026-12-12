from __future__ import annotations

from tars.server.chat_state import _append_assistant, _apply_user_message, clear_pending_plan
from tars.server.confirmation import PLAN_APPROVAL_BLOCKED_PREFIX


def record_plan_approval_blocked(state: dict, user_text: str, reason: str) -> str:
    _apply_user_message(state, user_text, [], internal=True)
    clear_pending_plan(state)
    message = f"{PLAN_APPROVAL_BLOCKED_PREFIX} {reason}"
    state["assistant_text"] = message
    _append_assistant(state)
    return message
