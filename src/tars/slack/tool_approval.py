"""Private, turn-bound approval for Slack thread owners."""
from __future__ import annotations

from html import escape

from tars.agentic.turn.turn_tool_approval import tool_approval_preview
from tars.execution_policy import policy_for_state
from tars.server.confirmation import current_tool_approval

_MAX_PREVIEW_BLOCK_CHARS = 3000
REVIEW_TOOL_REQUEST = "review tool request"
CANCEL_TOOL_REQUEST = "cancel tool request"
TOOL_APPROVAL_UNAVAILABLE = (
    "This request cannot be approved in Slack. The pending operations did not run. "
    f"The session owner can reply `{CANCEL_TOOL_REQUEST}`."
)
TOOL_APPROVAL_DELIVERY_FAILED = (
    "Slack could not deliver the private preview. The pending operations did not run. "
    f"The session owner can reply `{REVIEW_TOOL_REQUEST}` to retry or `{CANCEL_TOOL_REQUEST}` to cancel."
)


def is_approval_owner(state, user_id: str) -> bool:
    return bool(user_id) and state.get("user_id") == f"slack:{user_id}"


def pending_approval_uid(state: dict) -> str | None:
    uid = state.get("_current_turn_uid")
    pending = state.get("pending_tool")
    if isinstance(uid, str) and uid and isinstance(pending, dict) and pending.get("approval_turn_uid") == uid:
        return uid
    return None


def private_tool_approval(state, *, user_id: str, workspace_dir: str) -> str | None:
    # Slack reloads its session for each reply. A configured in-memory grant
    # cannot be reconstructed from the saved arguments alone.
    if not is_approval_owner(state, user_id) or policy_for_state(state).configured:
        return None
    uid = pending_approval_uid(state)
    if uid is None:
        return None
    approval = current_tool_approval(state, uid, workspace_dir=workspace_dir)
    if approval is None:
        return None
    pending, batch = approval
    text = escape(tool_approval_preview(batch, pending["approval_cwd"]), quote=False)
    return text if len(text) <= _MAX_PREVIEW_BLOCK_CHARS else None
