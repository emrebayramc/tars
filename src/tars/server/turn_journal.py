from __future__ import annotations

import uuid
from typing import Any


def ensure_turns(state: dict[str, Any]) -> list[dict[str, Any]]:
    turns = state.get("turns")
    if not isinstance(turns, list):
        turns = []
        state["turns"] = turns
    return turns


def begin_turn(
    state: dict[str, Any], *, turn_id: int, turn_uid: str, user_text: str, created_at: str
) -> None:
    turns = ensure_turns(state)
    turns.append(
        {
            "turn_id": turn_id,
            "turn_uid": turn_uid,
            "status": "pending",
            "user_text": user_text,
            "created_at": created_at,
            "updated_at": created_at,
        }
    )


def ensure_turn_uids(state: dict[str, Any]) -> bool:
    """Backfill immutable public IDs for turns saved before turn UIDs existed."""
    changed = False
    turns = ensure_turns(state)
    existing_turn_ids = {
        turn.get("turn_id", turn.get("id"))
        for turn in turns
        if isinstance(turn, dict) and isinstance(turn.get("turn_id", turn.get("id")), (int, str))
    }
    history = state.get("history")
    messages = history if isinstance(history, list) else []
    for message in messages:
        if not isinstance(message, dict):
            continue
        turn_id = message.get("turn_id")
        if not isinstance(turn_id, (int, str)) or turn_id in existing_turn_ids:
            continue
        turns.append({"turn_id": turn_id, "turn_uid": str(uuid.uuid4())})
        existing_turn_ids.add(turn_id)
        changed = True
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        if not isinstance(turn.get("turn_uid"), str) or not turn["turn_uid"].strip():
            turn["turn_uid"] = str(uuid.uuid4())
            changed = True
    turn_uids_by_id = {
        entry.get("turn_id", entry.get("id")): entry["turn_uid"]
        for entry in turns
        if isinstance(entry, dict) and isinstance(entry.get("turn_uid"), str)
        and isinstance(entry.get("turn_id", entry.get("id")), (int, str))
    }
    for message in messages:
        if not isinstance(message, dict) or message.get("turn_uid"):
            continue
        turn_id = message.get("turn_id")
        turn_uid = turn_uids_by_id.get(turn_id) if isinstance(turn_id, (int, str)) else None
        if turn_uid:
            message["turn_uid"] = turn_uid
            changed = True
    return changed


def has_terminal_assistant_message(state: dict[str, Any], turn_id: int) -> bool:
    history = state.get("history") or []
    return any(
        isinstance(msg, dict)
        and msg.get("role") == "assistant"
        and msg.get("turn_id") == turn_id
        and str(msg.get("content") or "").strip()
        for msg in history
    )


def finalize_turn(
    state: dict[str, Any],
    *,
    turn_id: int | None,
    status: str,
    updated_at: str,
    assistant_text: str = "",
    reason: str = "",
    extras: dict[str, Any] | None = None,
) -> None:
    if turn_id is None:
        return
    turns = ensure_turns(state)
    for entry in reversed(turns):
        if entry.get("turn_id") != turn_id:
            continue
        if status in {"awaiting_approval", "awaiting_question"}:
            entry.setdefault("wait_started_at", updated_at)
        elif entry.get("status") in {"awaiting_approval", "awaiting_question"}:
            entry["wait_ended_at"] = updated_at
        entry["status"] = status
        entry["updated_at"] = updated_at
        if assistant_text:
            entry["assistant_text"] = assistant_text
        if reason:
            entry["reason"] = reason
        if extras:
            entry["extras"] = {**(entry.get("extras") or {}), **extras}
        return


def interrupt_open_turns(
    state: dict[str, Any],
    *,
    updated_at: str,
    reason: str,
    assistant_text: str,
    skip_turn_id: int | None = None,
) -> bool:
    """Mark open turns as interrupted and append a system message in history.

    `skip_turn_id` is the turn currently executing in the worker thread; the
    healer must NOT mark it interrupted just because it is taking a long time.
    Doing so produces the misleading "Resend the request to retry." message
    next to a turn that later finishes with a real error or response.
    """
    turns = ensure_turns(state)
    changed = False
    for entry in turns:
        if entry.get("status") not in {"pending", "in_progress"}:
            continue
        turn_id = entry.get("turn_id")
        if skip_turn_id is not None and turn_id == skip_turn_id:
            continue
        entry["status"] = "interrupted"
        entry["updated_at"] = updated_at
        entry["reason"] = reason
        if turn_id is None or has_terminal_assistant_message(state, int(turn_id)):
            changed = True
            continue
        state.setdefault("history", []).append(
            {
                "role": "assistant",
                "content": assistant_text,
                "turn_id": turn_id,
                "tag": "system/interrupted",
            }
        )
        changed = True
    return changed
