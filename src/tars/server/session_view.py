"""Chat projections; complete diagnostic records remain in session exports."""

from __future__ import annotations

from typing import Any

from tars.attachments import attachment_message_text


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
            "content": tool_approval_preview(batch, pending),
            "extras": {**extras, "always_folders": (pending.get("outside_project") or {}).get("folders", [])},
        }
    return {
        **message,
        "content": "TARS asked for your approval.",
        "extras": {key: value for key, value in extras.items() if key != "approval"},
    }


def project_plan_approval(state: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """Strip stale plan approval markers once _pending_plan is cleared or superseded."""
    extras = message.get("extras")
    if not isinstance(extras, dict) or extras.get("approval") != "plan":
        return message
    from tars.server.confirmation import current_plan_approval

    if current_plan_approval(state, message.get("turn_uid")) is not None:
        return message
    return {
        **message,
        "extras": {key: value for key, value in extras.items() if key != "approval"},
    }


def project_attachments(message: dict[str, Any]) -> dict[str, Any]:
    """Show what the user wrote and attached, not the file contents added for the model."""
    names = message.get("attachment_names")
    if not names:
        return message
    view = {key: value for key, value in message.items() if key not in {"user_text", "attachment_names"}}
    view["content"] = attachment_message_text(message)
    return view


def session_history_view(history: list[Any] | None, *, state=None) -> list[Any]:
    messages = []
    for message in history or []:
        if isinstance(message, dict):
            message = project_attachments(message)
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
