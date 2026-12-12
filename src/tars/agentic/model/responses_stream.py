"""Streaming Responses wrapper (reasoning deltas, heartbeats)."""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from tars import model_provider

_log = logging.getLogger("tars.agentic")

_SENTINEL = object()
_EVENT_READ_TIMEOUT = 120.0
_ARGUMENT_PROGRESS_PREVIEW_CHARS = 240
_EMIT_TOOL_ARGUMENT_PROGRESS = os.environ.get("TARS_EMIT_TOOL_ARGUMENT_PROGRESS", "").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_SENSITIVE_ARGUMENT_KEY_RE = re.compile(
    r'((?:"?)(?:api[_-]?key|cookie|password|secret|token)(?:"?)\s*:\s*)'
    r'(?:"[^"]*"?|[^,\s}]+)',
    re.IGNORECASE,
)
_EMBEDDED_SECRET_RE = re.compile(
    r"(?i)"
    r"("
    r"(?:authorization|x-api-key|api-key)\s*:\s*(?:bearer\s+)?"
    r"|--(?:api-key|token|password|secret)\s+"
    r"|(?:API[_-]?KEY|TOKEN|PASSWORD|SECRET)=)"
    r"([^\s\"']+)"
)
_WHITESPACE_RE = re.compile(r"\s+")


def _drain_iterator(it, q: queue.Queue) -> None:
    try:
        for item in it:
            q.put(item)
        q.put(_SENTINEL)
    except BaseException as exc:
        q.put(exc)


def _tool_argument_event_key(event: Any) -> str:
    for attr in ("call_id", "item_id", "output_index", "id"):
        value = getattr(event, attr, None)
        if value is not None:
            return f"{attr}:{value}"
    return f"name:{getattr(event, 'name', '') or 'unknown'}"


def _redact_tool_arguments_preview(arguments: str) -> str:
    preview = arguments.strip()
    if not preview:
        return ""
    preview = _SENSITIVE_ARGUMENT_KEY_RE.sub(r'\1"<redacted>"', preview)
    preview = _EMBEDDED_SECRET_RE.sub(r"\1<redacted>", preview)
    preview = _WHITESPACE_RE.sub(" ", preview)
    if len(preview) > _ARGUMENT_PROGRESS_PREVIEW_CHARS:
        preview = preview[:_ARGUMENT_PROGRESS_PREVIEW_CHARS].rstrip() + "…"
    return preview


def consume_stream(
    kwargs: dict[str, Any],
    emit: Callable,
    timeout: float,
) -> Any:
    heartbeat_interval = 4.0

    deadline = time.monotonic() + timeout
    emitted_tool_names: set[str] = set()
    tool_argument_state: dict[str, dict[str, Any]] = {}
    commentary_items: dict[str, str] = {}
    commentary_pending: dict[str, str] = {}
    commentary_last_emit: dict[str, float] = {}
    last_heartbeat = time.monotonic()
    heartbeat_tick = 0

    def flush_commentary(item_id: str) -> None:
        text = commentary_pending.pop(item_id, "")
        if text:
            emit({"type": "commentary_delta", "id": item_id, "text": text})
            commentary_last_emit[item_id] = time.monotonic()

    stream = model_provider.responses(**kwargs)

    q: queue.Queue = queue.Queue()
    drainer = threading.Thread(target=_drain_iterator, args=(stream, q), daemon=True)
    drainer.start()

    resp = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Stream exceeded {timeout}s deadline")

        per_event_timeout = min(_EVENT_READ_TIMEOUT, remaining)
        try:
            event = q.get(timeout=per_event_timeout)
        except queue.Empty:
            raise TimeoutError(
                f"No stream event received in {per_event_timeout:.0f}s "
                f"(deadline {timeout}s, elapsed {timeout - remaining:.0f}s)"
            )

        if event is _SENTINEL:
            break
        if isinstance(event, BaseException):
            raise event

        now = time.monotonic()
        event_type = getattr(event, "type", None)

        if event_type == "response.output_item.added":
            item = getattr(event, "item", None)
            if getattr(item, "type", None) == "message" and getattr(item, "phase", None) == "commentary":
                item_id = str(
                    getattr(item, "id", None) or uuid4()
                )
                commentary_items[str(getattr(event, "output_index", 0))] = item_id
                commentary_last_emit[item_id] = now

        if event_type == "response.output_text.delta":
            item_id = commentary_items.get(str(getattr(event, "output_index", 0)))
            if not item_id and getattr(event, "item_id", None) in commentary_items.values():
                item_id = str(event.item_id)
            delta = getattr(event, "delta", "")
            if item_id and delta:
                commentary_pending[item_id] = commentary_pending.get(item_id, "") + delta
                if (len(commentary_pending[item_id]) >= 80 or "\n" in delta
                        or now - commentary_last_emit[item_id] >= 0.12):
                    flush_commentary(item_id)
                last_heartbeat = now

        if event_type in {"response.output_item.done", "response.completed"}:
            for item_id in list(commentary_pending):
                flush_commentary(item_id)

        if event_type == "response.reasoning_summary_text.delta":
            text = getattr(event, "text", "") or getattr(event, "delta", "")
            if text:
                emit({"type": "reasoning_delta", "text": text})
            last_heartbeat = now

        if event_type in (
            "response.function_call_arguments.delta",
            "response.function_call_arguments.done",
        ):
            key = _tool_argument_event_key(event)
            call_state = tool_argument_state.setdefault(
                key,
                {
                    "arguments": "",
                    "last_emit_at": 0.0,
                    "last_emit_len": 0,
                    "last_preview": "",
                    "name": "",
                },
            )
            fn_name = getattr(event, "name", None) or call_state.get("name") or ""
            if fn_name:
                call_state["name"] = fn_name
            display_name = fn_name or "tool"
            if fn_name and fn_name not in emitted_tool_names:
                emitted_tool_names.add(fn_name)
                emit({"type": "progress", "text": f"{fn_name}\u2026"})

            delta = getattr(event, "delta", None)
            if isinstance(delta, str) and delta:
                call_state["arguments"] = str(call_state.get("arguments") or "") + delta
            done_arguments = getattr(event, "arguments", None)
            if (
                event_type == "response.function_call_arguments.done"
                and isinstance(done_arguments, str)
            ):
                call_state["arguments"] = done_arguments

            arguments = str(call_state.get("arguments") or "")
            preview = _redact_tool_arguments_preview(arguments)
            last_preview = str(call_state.get("last_preview") or "")
            should_emit_preview = (
                _EMIT_TOOL_ARGUMENT_PROGRESS
                and bool(preview)
                and preview != last_preview
                and event_type == "response.function_call_arguments.done"
            )
            if should_emit_preview:
                emit(
                    {
                        "type": "progress",
                        "text": f"{display_name} args ready ({len(arguments)} chars)",
                    }
                )
                call_state["last_emit_at"] = now
                call_state["last_emit_len"] = len(arguments)
                call_state["last_preview"] = preview
            last_heartbeat = now

        if event_type == "response.completed":
            resp = getattr(event, "response", None)

        if now - last_heartbeat >= heartbeat_interval:
            heartbeat_tick += 1
            dots = "\u2022" * ((heartbeat_tick % 3) + 1)
            emit({"type": "progress", "text": f"Thinking {dots}"})
            last_heartbeat = now

    if resp is None:
        raise RuntimeError(
            "responses stream ended without response.completed event "
            "(response_protocol_incomplete)"
        )

    return resp
