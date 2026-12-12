"""Render answer text independently of outcome validation and control mutations."""
from __future__ import annotations

import json
from typing import Any

from tars.agentic.terminal.terminal_decision import terminal_answer, terminal_decision


def terminal_action_data(content: str) -> dict[str, str] | None:
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
        return None
    action = data.get("next_action")
    kind = data.get("next_action_kind")
    scope = data.get("next_action_scope")
    if (
        not isinstance(action, str) or not action.strip()
        or not isinstance(kind, str) or kind not in {"execute", "wait", "input", "approval"}
        or not isinstance(scope, str) or scope not in {"continuation", "correction", "new_goal"}
    ):
        return None
    offer = {"kind": kind, "scope": scope, "text": action.strip()}
    basis = data.get("next_action_basis")
    if kind == "execute" and basis in ("required_work", "additional_confidence"):
        offer["basis"] = basis
    prerequisite = data.get("next_action_prerequisite")
    if scope == "continuation" and isinstance(prerequisite, str) and prerequisite.strip():
        offer["prerequisite"] = prerequisite.strip()
    return offer


def terminal_action_offer(content: str, rendered: str) -> dict[str, str] | None:
    offer = terminal_action_data(content)
    if (offer is None or offer["kind"] == "approval"
            or not rendered.rstrip().endswith(f"Next action: {offer['text']}")):
        return None
    return offer


def format_terminal_response(
    content: str, state: dict[str, Any] | None = None, *, include_next_action: bool = True,
    diagnostic: str = "",
) -> str:
    answer = terminal_answer(content)
    if diagnostic:
        answer += "\n\n" + diagnostic
    elif state is not None:
        from tars.agentic.terminal.terminal_read_repair import read_repair_qualification
        from tars.runtime_context import turn_scratch

        if turn_scratch(state).get("_completion_citation_repair"):
            note = read_repair_qualification(state, terminal_decision(content))
            if note:
                answer += "\n\n" + note
    offer = terminal_action_data(content) if include_next_action else None
    if offer is not None:
        return answer + "\n\nNext action: " + offer["text"]
    if include_next_action:
        decision = terminal_decision(content)
        if decision is not None and (note := decision.no_action_note()):
            return answer + "\n\n" + note
    return answer
