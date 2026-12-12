"""Render user question pauses without inventing an answer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tars.agentic.terminal.terminal_rendering import format_terminal_response, terminal_action_data


def terminal_approval_updates(
    state: dict[str, Any], content: str, *, diagnostic: str = "",
) -> dict[str, Any]:
    """Reuse question persistence and answer validation for proposed permissions."""
    offer = terminal_action_data(content)
    if offer is None or offer["kind"] != "approval":
        return {}
    action = offer["text"]
    turn_uid = state.get("_current_turn_uid")
    if not action or not isinstance(turn_uid, str) or not turn_uid:
        raise ValueError("approval request requires an action and a source turn")
    return {
        "_pending_questions": [{
            "id": f"next-action-approval:{turn_uid}",
            "prompt": action,
            "allow_multiple": False,
            "options": [
                {"id": "approve", "label": "Approve"},
                {"id": "decline", "label": "Don't approve"},
            ],
        }],
        "_pending_questions_preamble": format_terminal_response(
            content, state, include_next_action=False, diagnostic=diagnostic,
        ),
    }


def question_pause_text(
    state: dict[str, Any], content: str, results: list[dict[str, Any]],
    format_response: Callable[..., str], format_questions: Callable[..., str],
) -> tuple[str, str, bool]:
    pending = state.get("_pending_questions") or []
    markdown = format_questions(pending) if pending else ""
    fallback = "\n\n".join(str(result.get("content") or "") for result in results).strip()
    preamble = format_response(content, state, include_next_action=False) if content.strip() else ""
    return preamble or markdown or fallback, preamble, bool(pending)
