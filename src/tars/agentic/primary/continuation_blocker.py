"""Carry a previous typed outcome and exact offered prerequisite into its continuation."""
from __future__ import annotations

from typing import Any


def prior_continuation_blocker(
    state: dict[str, Any], *, turn_uid: str, user_text: str,
) -> dict[str, Any]:
    history = state.get("history") or []
    current_index = next((
        index for index, entry in enumerate(history)
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_uid and entry.get("content") == user_text
    ), None)
    if current_index is None:
        return {}
    current = history[current_index]
    current_extras = current.get("extras")
    selected = current_extras.get("selected_next_action_source") if isinstance(current_extras, dict) else None
    if selected:
        from tars.server.selected_next_action import parse_selected_action

        source_uid, selected_scope = parse_selected_action(selected)
        if selected_scope in {"new_goal", "correction"}:
            return {}
        preceding = next((
            entry for entry in reversed(history[:current_index])
            if isinstance(entry, dict) and entry.get("role") == "assistant"
            and entry.get("turn_uid") == source_uid
        ), None)
    else:
        preceding = next((
            entry for entry in reversed(history[:current_index])
            if isinstance(entry, dict) and entry.get("role") in {"user", "assistant"}
        ), None)
    if not isinstance(preceding, dict) or preceding.get("role") != "assistant":
        return {}
    extras = preceding.get("extras")
    offer = extras.get("next_action") if isinstance(extras, dict) else None
    exact_offer = (
        isinstance(offer, dict) and offer.get("scope") == "continuation"
        and offer.get("text") == user_text
    )
    source_uid = preceding.get("turn_uid")
    if not isinstance(source_uid, str) or not source_uid:
        return {}
    context: dict[str, Any] = {"source_turn_uid": source_uid}
    if exact_offer:
        prerequisite = offer.get("prerequisite")
        if isinstance(prerequisite, str) and prerequisite.strip():
            context["prerequisite"] = prerequisite.strip()[:600]
    prior_turn = next((
        turn for turn in reversed(state.get("turns") or [])
        if isinstance(turn, dict) and turn.get("turn_uid") == source_uid
    ), None)
    prior_extras = prior_turn.get("extras") if prior_turn else None
    outcome = prior_extras.get("outcome") if isinstance(prior_extras, dict) else None
    if isinstance(outcome, dict) and outcome.get("status") == "blocked":
        context["status"] = "blocked"
        call_id = outcome.get("call_id")
        if isinstance(call_id, str) and call_id:
            context["blocker_call_id"] = call_id
    if not exact_offer and (selected or context.get("status") != "blocked"):
        return {}
    return context if len(context) > 1 else {}
