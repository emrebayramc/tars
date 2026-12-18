import json


def turn_accepted_event(
    session_id: str, turn_id: int | None, queued_message_id: str = "", *, turn_uid: str | None = None,
) -> dict[str, str]:
    return {
        "event": "turn_accepted",
        "data": json.dumps(
            {
                "session_id": session_id,
                "turn_id": turn_id,
                **({"turn_uid": turn_uid} if turn_uid else {}),
                "queued_message_id": queued_message_id,
            }
        ),
    }
