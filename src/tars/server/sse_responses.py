from __future__ import annotations

import json
import logging
from typing import Any

from sse_starlette.sse import EventSourceResponse


def done_response(payload: dict[str, Any]) -> EventSourceResponse:
    async def event_generator():
        yield {"event": "done", "data": json.dumps(payload)}

    return EventSourceResponse(event_generator(), ping=15, send_timeout=30)


def busy_response(payload: dict[str, Any]) -> EventSourceResponse:
    async def event_generator():
        yield {"event": "error", "data": json.dumps(payload)}

    return EventSourceResponse(event_generator(), ping=15)


def chat_stream_response(events, session_id: str, logger: logging.Logger) -> EventSourceResponse:
    async def captured_events():
        try:
            async for event in events:
                yield event
        except Exception:
            logger.exception("uncaught chat stream exception for session %s", session_id)
            raise

    return EventSourceResponse(captured_events(), ping=15)
