"""Read source-bound continuations saved by the retired turn-limit policy."""

from __future__ import annotations

from typing import Any


def selected_iteration_checkpoint(
    state: dict[str, Any], previous: dict[str, Any], user_text: str,
) -> dict[str, Any] | None:
    extras = previous.get("extras") or {}
    checkpoint = extras.get("iteration_checkpoint")
    if (
        previous.get("status") != "completed" or not isinstance(checkpoint, dict)
        or checkpoint.get("turn_id") != previous.get("turn_id")
        or checkpoint.get("turn_uid") != previous.get("turn_uid")
    ):
        return None
    current_uid = state.get("_current_turn_uid")
    user = next((
        entry for entry in reversed(state.get("history") or [])
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == current_uid
    ), None)
    selection = (user.get("extras") or {}).get("selected_next_action_source") if user else None
    if not selection:
        return None
    from tars.server.selected_next_action import parse_selected_action

    source_uid, scope = parse_selected_action(selection)
    if source_uid != previous["turn_uid"] or scope != "continuation":
        return None
    assistant = next((
        entry for entry in reversed(state.get("history") or [])
        if isinstance(entry, dict) and entry.get("role") == "assistant"
        and entry.get("turn_uid") == source_uid
    ), None)
    offer = (assistant.get("extras") or {}).get("next_action") if assistant else None
    if (
        not isinstance(offer, dict) or offer.get("kind") != "execute"
        or offer.get("scope") != "continuation" or offer.get("text") != user_text
    ):
        return None
    view = state.get("_objective_compatibility")
    if not isinstance(view, dict) or (
        view.get("focused_root_id") != checkpoint.get("root_id")
        or view.get("active_node_id") != checkpoint.get("node_id")
    ):
        raise ValueError("Selected iteration checkpoint no longer has the same work focus.")
    return checkpoint
