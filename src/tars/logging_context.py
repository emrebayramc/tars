from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

SESSION_ID_PLACEHOLDER = "-"
TURN_ID_PLACEHOLDER = "-"
LOG_FORMAT = "%(asctime)s %(name)s %(levelname)s [sid=%(session_id)s tid=%(turn_id)s] %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"

_session_id_var: ContextVar[str] = ContextVar("tars_logging_session_id", default=SESSION_ID_PLACEHOLDER)
_turn_id_var: ContextVar[str] = ContextVar("tars_logging_turn_id", default=TURN_ID_PLACEHOLDER)
_FILTER_ATTR = "_tars_logging_context_filter"


class LoggingContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "_tars_context_applied", False):
            record.session_id = _session_id_var.get()
            record.turn_id = _turn_id_var.get()
            record._tars_context_applied = True
        return True


def _apply_filter(handler: logging.Handler, flt: LoggingContextFilter) -> None:
    if getattr(handler, _FILTER_ATTR, None) is flt:
        return
    handler.addFilter(flt)
    setattr(handler, _FILTER_ATTR, flt)


def install_logging_context() -> None:
    root = logging.getLogger()
    flt = getattr(root, _FILTER_ATTR, None)
    if not isinstance(flt, LoggingContextFilter):
        flt = LoggingContextFilter()
        root.addFilter(flt)
        setattr(root, _FILTER_ATTR, flt)
    for handler in root.handlers:
        _apply_filter(handler, flt)


@contextmanager
def bind_logging_context(*, session_id: str | None = None, turn_id: object | None = None) -> Iterator[None]:
    session_text = str(session_id).strip() if session_id is not None else SESSION_ID_PLACEHOLDER
    if not session_text:
        session_text = SESSION_ID_PLACEHOLDER
    turn_text = str(turn_id).strip() if turn_id is not None else TURN_ID_PLACEHOLDER
    if not turn_text:
        turn_text = TURN_ID_PLACEHOLDER
    session_token: Token[str] = _session_id_var.set(session_text)
    turn_token: Token[str] = _turn_id_var.set(turn_text)
    try:
        yield
    finally:
        _turn_id_var.reset(turn_token)
        _session_id_var.reset(session_token)
