"""Durable receipt identities for IDE-queued chat turns."""

from __future__ import annotations

from sse_starlette.sse import EventSourceResponse


def accepted_queued_turn_id(state: dict, message_id: str) -> int | None:
    if not message_id:
        return None
    for entry in reversed(state.get("history") or []):
        if (
            isinstance(entry, dict)
            and entry.get("role") == "user"
            and entry.get("queued_message_id") == message_id
        ):
            turn_id = entry.get("turn_id")
            return turn_id if isinstance(turn_id, int) else None
    return None


def accepted_queued_message_ids(state: dict) -> list[str]:
    return [
        entry["queued_message_id"]
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("role") == "user"
        and isinstance(entry.get("queued_message_id"), str)
    ]


def accepted_queue_origin_ids(state: dict) -> list[str]:
    return [
        entry["queue_origin_id"]
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("role") == "user"
        and isinstance(entry.get("queue_origin_id"), str)
    ]


def remember_queued_request(state: dict, message_id: str, origin_id: str) -> None:
    if message_id:
        state["history"][-1]["queued_message_id"] = message_id
    if origin_id:
        state["history"][-1]["queue_origin_id"] = origin_id


def save_chat_turn(
    *, working_dir: str, session_id: str, state: dict, expected_turn: tuple[str, str],
    message_id: str, origin_id: str,
) -> bool:
    from tars.server.session_store import save_staged_turn

    def stage(snapshot: dict) -> None:
        if message_id or origin_id:
            history = snapshot["history"]
            snapshot["history"] = [*history[:-1], dict(history[-1])]
            remember_queued_request(snapshot, message_id, origin_id)

    return save_staged_turn(
        working_dir=working_dir, session_id=session_id, state=state, expected_turn=expected_turn,
        staged=stage, publish=lambda: remember_queued_request(state, message_id, origin_id),
    )


def duplicate_queued_response(
    session_id: str, turn_id: int, message_id: str
) -> EventSourceResponse:
    from tars.server.turn_acceptance_event import turn_accepted_event

    async def events():
        yield turn_accepted_event(session_id, turn_id, message_id)

    return EventSourceResponse(events(), ping=15)
