"""Capture the SDK's serialized HTTP body without recording credentials."""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from tars.llm_request_store import initialize_request_store, request_store_path, save_request

_log = logging.getLogger("tars.llm_request_capture")


def _append_capture_failure(state: dict[str, Any], failure: dict[str, Any]) -> None:
    if not state.get("_session_deleted"):
        state.setdefault("_llm_request_capture_failures", []).append(failure)


def bind_request_capture(state: dict[str, Any], session_file: Path) -> None:
    root = request_store_path(session_file)
    root_str = os.path.realpath(str(root))
    # A deleted/recreated session must never accept writes from its old workers.
    store_str = os.path.realpath(os.path.join(root_str, uuid4().hex))
    if not store_str.startswith(root_str + os.sep):
        raise ValueError("Invalid request capture store path")
    store = Path(store_str)
    state["_llm_request_store"] = str(store)
    state["_llm_request_failure_sink"] = lambda failure: _append_capture_failure(state, failure)
    try:
        initialize_request_store(root)
        store.mkdir(mode=0o700)
    except OSError as error:
        report = {
            "session_id": state["session_id"], "turn_uid": None,
            "captured_at": datetime.now(UTC).isoformat(), "purpose": "capture_initialization",
        }
        _report_storage_failure(state["_llm_request_failure_sink"], report, error)


def _report_storage_failure(
    sink: Callable[[dict[str, Any]], None] | None, metadata: dict[str, Any], error: OSError,
) -> None:
    if sink is None:
        raise error
    failure = {
        **metadata,
        "capture_error": {
            "type": type(error).__name__, "errno": error.errno, "message": str(error),
        },
    }
    sink(failure)
    _log.error(
        "LLM request capture storage failed sid=%s request=%s",
        metadata["session_id"], metadata.get("id", "initialization"),
        exc_info=(type(error), error, error.__traceback__),
    )


@dataclass(frozen=True)
class RequestCapture:
    store: str
    session_id: str
    turn_id: int | None
    turn_uid: str | None
    purpose: str
    iteration: int | None = None
    attempt: int | None = None
    agent: str | None = None
    on_failure: Callable[[dict[str, Any]], None] | None = field(
        default=None, compare=False, repr=False,
    )

    def record(self, request: httpx.Request, *, model: str) -> None:
        body = request.read()
        # Headers and arbitrary URL queries may contain authentication secrets.
        endpoint = request.url.copy_with(username="", password="", query=None, fragment=None)
        metadata = {
            "id": f"{time.time_ns():020d}-{uuid4().hex}",
            "captured_at": datetime.now(UTC).isoformat(),
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "turn_uid": self.turn_uid,
            "purpose": self.purpose,
            "iteration": self.iteration,
            "attempt": self.attempt,
            "agent": self.agent,
            "model": model,
            "method": request.method,
            "endpoint": str(endpoint),
            "api_version": request.url.params.get("api-version"),
            "body_bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        try:
            save_request(Path(self.store), metadata, body)
        except OSError as error:
            _report_storage_failure(self.on_failure, metadata, error)


current_request_capture: ContextVar[RequestCapture | None] = ContextVar(
    "current_request_capture", default=None,
)


@contextmanager
def capture_requests(capture: RequestCapture | None):
    token = current_request_capture.set(capture)
    try:
        yield
    finally:
        current_request_capture.reset(token)


def request_capture(
    state: dict[str, Any] | None, purpose: str, *,
    iteration: int | None = None, attempt: int | None = None,
    agent: str | None = None, include_turn: bool = True,
) -> RequestCapture | None:
    if state is None or not state.get("_llm_request_store"):
        current = current_request_capture.get()
        return replace(
            current, purpose=purpose, iteration=iteration, attempt=attempt, agent=agent,
            turn_id=current.turn_id if include_turn else None,
            turn_uid=current.turn_uid if include_turn else None,
        ) if current else None
    return RequestCapture(
        store=state["_llm_request_store"],
        session_id=state["session_id"],
        turn_id=state.get("_current_turn_id") if include_turn else None,
        turn_uid=state.get("_current_turn_uid") if include_turn else None,
        purpose=purpose, iteration=iteration, attempt=attempt, agent=agent,
        on_failure=state.get("_llm_request_failure_sink"),
    )
