"""Per-session append-only SSE event log for connection-independent replay."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LoggedStreamEvent:
    offset: int
    event: str
    data: str


class SessionEventLog:
    def __init__(self) -> None:
        self._events: list[LoggedStreamEvent] = []
        self._lock = threading.Lock()

    def append(self, event: str, data: str) -> int:
        with self._lock:
            offset = len(self._events)
            self._events.append(LoggedStreamEvent(offset=offset, event=event, data=data))
            return offset

    def replay(self, from_offset: int) -> list[LoggedStreamEvent]:
        with self._lock:
            if from_offset <= 0:
                return list(self._events)
            return [item for item in self._events if item.offset >= from_offset]

    def latest_offset(self) -> int:
        with self._lock:
            return len(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def get_or_create_event_log(ctx: Any, session_id: str) -> SessionEventLog:
    logs = ctx.session_event_logs
    log = logs.get(session_id)
    if log is None:
        log = SessionEventLog()
        logs[session_id] = log
    return log


def log_sse_event(ctx: Any, session_id: str, event: dict[str, str]) -> int:
    event_name = str(event.get("event") or "")
    data = str(event.get("data") or "")
    if event_name in {"tool_execute", "ping"}:
        return get_or_create_event_log(ctx, session_id).latest_offset()
    if not event_name:
        return get_or_create_event_log(ctx, session_id).latest_offset()
    return get_or_create_event_log(ctx, session_id).append(event_name, data)
