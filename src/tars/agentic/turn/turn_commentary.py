"""Publish public assistant commentary without duplicating streamed text."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _current_extras(state: dict[str, Any]) -> dict[str, Any]:
    uid = state.get("_current_turn_uid")
    if not uid:
        return {}
    return next((turn.get("extras") or {} for turn in reversed(state.get("turns") or [])
                 if turn.get("turn_uid") == uid), {})


def commentary_count(state: dict[str, Any]) -> int:
    return len(_current_extras(state).get("commentary_messages") or [])


def last_public_update(state: dict[str, Any]) -> str | None:
    """Carry one visible update across full replays, never across user steering."""
    extras = _current_extras(state)
    messages = extras.get("commentary_messages")
    if not messages:
        return None
    steering = extras.get("steering_messages")
    anchor = steering[-1]["turn_uid"] if steering else state["_current_turn_uid"]
    last = messages[-1]
    if last.get("after_user_turn_uid") == anchor:
        return last.get("text")
    return None


def publish_unstreamed_commentary(
    state: dict[str, Any], iteration: int, message_id: str | None, text: str,
    emit: Callable[[dict[str, Any]], None], first_message: int,
) -> None:
    turn_uid = state.get("_current_turn_uid")
    messages = _current_extras(state).get("commentary_messages") or []
    matching = [
        message for message in messages[first_message:]
        if message_id and message["id"] == message_id
    ]
    if matching:
        streamed = "".join(message["text"] for message in matching)
        if text.startswith(streamed):
            remainder = text[len(streamed):]
            if remainder:
                emit({"type": "commentary_delta", "id": matching[-1]["id"], "text": remainder})
            return
    emit({
        "type": "commentary_delta",
        "id": message_id or f"iteration:{turn_uid}:{iteration}:{len(messages)}",
        "text": text,
    })
