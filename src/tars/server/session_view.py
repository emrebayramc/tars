"""Chat projections; complete diagnostic records remain in session exports."""

from __future__ import annotations

from typing import Any


def _delivery_view(assessment: Any) -> Any:
    if not isinstance(assessment, dict):
        return assessment
    return {
        key: assessment[key]
        for key in (
            "deliverable", "status", "remaining", "counts", "holds",
            "unapplied_resolutions",
        )
        if key in assessment
    }


def project_tool_approval(state: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """Render only the still-pending approval, without writing its preview to history."""
    extras = message.get("extras")
    if not isinstance(extras, dict) or extras.get("approval") != "tool":
        return message
    from tars.agentic.turn.turn_tool_approval import tool_approval_preview
    from tars.server.confirmation import current_tool_approval

    approval = current_tool_approval(state, message.get("turn_uid"))
    if approval is not None:
        pending, batch = approval
        return {
            **message,
            "content": tool_approval_preview(batch, pending["approval_cwd"]),
        }
    return {
        **message,
        "content": "This tool approval is no longer pending.",
        "extras": {key: value for key, value in extras.items() if key != "approval"},
    }


def project_plan_approval(state: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """Strip stale plan approval markers once _pending_plan is cleared or superseded."""
    extras = message.get("extras")
    if not isinstance(extras, dict) or extras.get("approval") != "plan":
        return message
    pending = state.get("_pending_plan")
    uid = message.get("turn_uid")
    pending_uid = pending.get("turn_uid") if isinstance(pending, dict) else None
    is_current = isinstance(pending, dict) and (
        (isinstance(uid, str) and bool(uid) and pending_uid == uid)
        or (not pending_uid and pending.get("turn_id") is not None)
    )
    if is_current:
        return message
    return {
        **message,
        "extras": {key: value for key, value in extras.items() if key != "approval"},
    }


def session_history_view(history: list[Any] | None, *, state=None) -> list[Any]:
    messages = []
    for message in history or []:
        if state is not None and isinstance(message, dict):
            message = project_tool_approval(state, message)
            message = project_plan_approval(state, message)
        extras = message.get("extras") if isinstance(message, dict) else None
        if isinstance(extras, dict) and "delivery_assessment" in extras:
            message = {
                **message,
                "extras": {
                    **extras,
                    "delivery_assessment": _delivery_view(extras["delivery_assessment"]),
                },
            }
        messages.append(message)
    return messages


def session_turns_view(turns: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    visible = []
    for turn in turns or []:
        extras = turn.get("extras")
        if not isinstance(extras, dict):
            visible.append(turn)
            continue
        projected = {
            key: extras[key]
            for key in ("commentary_messages", "tool_availability")
            if key in extras
        }
        # Completed assessments render from history. Only a pending turn needs
        # its assessment here; audit copies and raw terminal responses do not.
        if turn.get("status") == "pending" and "delivery_assessment" in extras:
            projected["delivery_assessment"] = _delivery_view(extras["delivery_assessment"])
        visible.append({**turn, "extras": projected})
    return visible
