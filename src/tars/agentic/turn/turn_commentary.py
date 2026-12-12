"""Publish public assistant commentary without duplicating streamed text."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def commentary_count(state: dict[str, Any]) -> int:
    turn = next((turn for turn in state.get("turns") or []
                 if turn.get("turn_uid") == state.get("_current_turn_uid")), None)
    return len((turn.get("extras") or {}).get("commentary_messages", []) if turn else [])


def publish_unstreamed_commentary(
    state: dict[str, Any], iteration: int, message_id: str | None, text: str,
    emit: Callable[[dict[str, Any]], None], first_message: int,
) -> None:
    turn_uid = state.get("_current_turn_uid")
    turn = next((turn for turn in state.get("turns") or []
                 if turn.get("turn_uid") == turn_uid), None)
    messages = (turn.get("extras") or {}).get("commentary_messages", []) if turn else []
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
