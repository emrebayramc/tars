from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import Request

from tars.agentic.context.context_telemetry import context_inspector_payload
from tars.agentic.model.active_model_state import active_model_payload
from tars.agentic.usage._usage import usage_payload
from tars.runtime_context import turn_resources
from tars.server.chat_state import _now_utc
from tars.server.remote_tool_inbox import (
    clear_result_broker,
    remote_tool_dispatch_allowed,
    reset_result_broker,
)
from tars.server.turn_journal import finalize_turn
from tars.skills.runtime_state import skills_payload

_log = logging.getLogger("tars.server")


def _is_timeout_exc(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError)


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        chain.append(cur)
        seen.add(id(cur))
        nxt = cur.__cause__ if isinstance(cur.__cause__, BaseException) else None
        if nxt is None and isinstance(cur.__context__, BaseException):
            nxt = cur.__context__
        cur = nxt
    return chain


def _is_transport_disconnect_exc(exc: BaseException) -> bool:
    type_names = {
        "RemoteProtocolError",
        "ReadError",
        "WriteError",
        "ProtocolError",
        "TransportError",
        "ClosedResourceError",
    }
    keywords = (
        "incomplete chunked read",
        "peer closed connection",
        "server disconnected",
        "connection reset",
        "connection closed",
        "remoteprotocolerror",
    )
    for item in _exception_chain(exc):
        if _is_timeout_exc(item):
            return False
        name = type(item).__name__
        module = type(item).__module__
        text = str(item).lower()
        if name in type_names and (module.startswith("httpx") or module.startswith("httpcore")):
            return True
        if any(keyword in text for keyword in keywords):
            return True
    return False


def _pending_badge(state: dict[str, Any]) -> str:
    if isinstance(state.get("pending_tool"), dict):
        return "pending_tool"
    return ""


def _joined_streaming_text(state: dict[str, Any]) -> str:
    chunks = state.get("_streaming_text") or []
    if not isinstance(chunks, list) or not chunks:
        return ""
    return "".join(str(chunk) for chunk in chunks)


def _joined_reasoning_stream(state: dict[str, Any]) -> str:
    chunks = state.get("_reasoning_stream_chunks") or []
    if not isinstance(chunks, list) or not chunks:
        return ""
    return "".join(str(chunk) for chunk in chunks)


def _live_progress_lines(state: dict[str, Any]) -> list[str]:
    from tars.server.turn_admission import pending_chat_admission

    admission = pending_chat_admission(state)
    if admission is not None:
        return [admission.progress_text()]
    return [str(line) for line in (state.get("_progress_lines") or [])]


def _live_stream_snapshot(state: dict[str, Any]) -> dict[str, Any] | None:
    from tars.server.turn_admission import pending_chat_admission

    admission = pending_chat_admission(state)
    if admission is not None:
        return {
            "turn_uid": state.get("_current_turn_uid"), "admission_pending": True,
            "progress_lines": [admission.progress_text()], "progress_count": 0,
            "streaming_text": "", "reasoning_text": "", "commentary_messages": [],
            "evidence_round_count": 0, "commentary_count": 0, "text_char_count": 0,
            "reasoning_char_count": 0, "file_change_count": 0,
        }
    progress_lines = _live_progress_lines(state)
    streaming_text = _joined_streaming_text(state)
    reasoning_text = _joined_reasoning_stream(state)
    commentary_events = state.get("_commentary_events") or []
    file_changes = state.get("_file_changes") or []
    context_inspector = context_inspector_payload(state)
    if not progress_lines and not streaming_text and not reasoning_text and not commentary_events and not file_changes:
        return None
    payload = {
        "turn_uid": state.get("_current_turn_uid"),
        "evidence_round_count": len(state.get("_turn_evidence_rounds") or []),
        "progress_lines": progress_lines,
        "streaming_text": streaming_text,
        "reasoning_text": reasoning_text,
        "commentary_messages": (
            next((turn.get("extras", {}).get("commentary_messages", [])
                  for turn in reversed(state.get("turns") or [])
                  if turn.get("turn_uid") == state.get("_current_turn_uid")), [])
        ),
        "commentary_count": len(commentary_events),
        "progress_count": len(progress_lines),
        "text_char_count": len(streaming_text),
        "reasoning_char_count": len(reasoning_text),
        "file_change_count": len(file_changes),
    }
    if context_inspector.get("records"):
        payload["context_inspector"] = context_inspector
    skills = skills_payload(state)
    if skills.get("available") or skills.get("active"):
        payload["skills"] = skills
    active_model = active_model_payload(state)
    if active_model.get("model"):
        payload["active_model"] = active_model
    usage = usage_payload(state)
    if usage.get("by_model"):
        payload["usage"] = usage
    return payload


def _non_negative_int(value: str | None) -> int:
    if not value:
        return 0
    text = value.strip()
    if not text.isdigit():
        return 0
    parsed = int(text)
    return parsed if parsed > 0 else 0


def _turn_has_meaningful_progress(state: dict[str, Any]) -> bool:
    if state.get("_turn_evidence_rounds"):
        return True
    if state.get("_turn_function_chain"):
        return True
    if state.get("_file_changes"):
        return True
    if _joined_streaming_text(state):
        return True
    if _joined_reasoning_stream(state):
        return True
    progress_lines = [str(line) for line in (state.get("_progress_lines") or [])]
    significant_lines = [
        line
        for line in progress_lines
        if line
        and line != "Classifying request…"
        and not line.startswith("Connection to the model/backend dropped; retrying turn once")
    ]
    return bool(significant_lines)


def _emit_progress_line(state: dict[str, Any], text: str) -> None:
    cb = turn_resources(state).on_progress
    if callable(cb):
        cb(text)
        return
    progress_lines = state.setdefault("_progress_lines", [])
    if not progress_lines or progress_lines[-1] != text:
        progress_lines.append(text)


def _cleanup_chat_stream_state(state: dict[str, Any], *, turn_finished: bool) -> None:
    if not turn_finished:
        return
    from tars.execution_approval import handoff_pending_approval

    background_scope = (state.get("_current_turn_id"), state.get("_turn_token"))
    new_token = str(uuid.uuid4())
    handoff_pending_approval(state, new_token)
    state["_turn_token"] = new_token
    from tars.agentic.subagents.background_delivery import cancel_running_background

    cancel_running_background(state, scope=background_scope)
    state.pop("_progress_lines", None)
    state.pop("_streaming_text", None)
    state.pop("_reasoning_stream_chunks", None)
    state.pop("_commentary_events", None)


def remote_tool_execution_error(state: dict[str, Any], request: Request) -> str | None:
    from tars.remote_execution_capabilities import REMOTE_TOOLS_HEADER, parse_remote_tools
    from tars.remote_execution_receipts import (
        REMOTE_RESULT_SCHEMA_HEADER,
        REMOTE_RESULT_SCHEMA_VERSION,
    )

    if state.get("_remote_execution_required") and request.headers.get("x-tool-execution") != "remote":
        return (
            "this session is configured for remote tool execution but the request "
            "is missing 'X-Tool-Execution: remote'; refusing to silently fall back "
            "to backend-local execution"
        )
    if (request.headers.get("x-tool-execution") == "remote"
            and request.headers.get(REMOTE_RESULT_SCHEMA_HEADER) != REMOTE_RESULT_SCHEMA_VERSION):
        return (
            f"remote executor must declare {REMOTE_RESULT_SCHEMA_HEADER}: "
            f"{REMOTE_RESULT_SCHEMA_VERSION} and return structured shell_execution "
            "receipts (state, code, output_truncated). No turn was admitted."
        )
    if request.headers.get("x-tool-execution") == "remote":
        try:
            parse_remote_tools(request.headers.get(REMOTE_TOOLS_HEADER))
        except ValueError as exc:
            _log.warning("invalid remote tool capabilities header: %s", exc)
            return "Invalid remote tool capabilities header."
    return None


def _configure_remote_tool_execution(state: dict[str, Any], request: Request) -> None:
    error = remote_tool_execution_error(state, request)
    if error:
        raise RuntimeError(error)
    if request.headers.get("x-tool-execution") == "remote":
        from tars.remote_execution_capabilities import REMOTE_TOOLS_HEADER, bind_remote_tools

        bind_remote_tools(state, request.headers.get(REMOTE_TOOLS_HEADER))
        reset_result_broker(state)
        state["_tool_calls_pending"] = []
        state["_remote_execution_required"] = True
        return
    state.pop("_remote_executor_tools", None)
    state.pop("_remote_executor_tools_turn_uid", None)
    clear_result_broker(state)
    state.pop("_tool_calls_pending", None)


def _pending_tool_events(
    state: dict[str, Any],
    delivered_tool_call_ids: set[str] | None = None,
) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    if not remote_tool_dispatch_allowed(state):
        return events
    pending_tools = state.get("_tool_calls_pending")
    if not isinstance(pending_tools, list) or not pending_tools:
        return []
    from tars.server.remote_tool_inbox_state import inbox_results

    received_ids = {
        str(result.get("tool_call_id") or "") for result in inbox_results(state)
    }
    delivered_ids = delivered_tool_call_ids or set()
    # Re-emit calls without accepted inbox results. The IDE coordinator uses
    # call IDs to redeliver cached results if its original POST was lost.
    for batch_payload in pending_tools:
        if not isinstance(batch_payload, list):
            continue
        filtered_batch = [
            call
            for call in batch_payload
            if isinstance(call, dict)
            and str(call.get("call_id") or "") not in delivered_ids | received_ids
        ]
        if not filtered_batch:
            continue
        turn_id = state.get("_current_turn_id")
        payload: dict[str, Any] = {"batch": filtered_batch}
        if isinstance(turn_id, int):
            payload["turn_id"] = turn_id
        events.append({"event": "tool_execute", "data": json.dumps(payload)})
        if delivered_tool_call_ids is not None:
            for call in filtered_batch:
                delivered_tool_call_ids.add(str(call.get("call_id") or ""))
    return events


def _transport_interruption_message(state: dict[str, Any]) -> str:  # noqa: ARG001
    return "Connection dropped before the turn finished."


def _record_interrupted_turn(
    state: dict[str, Any],
    *,
    assistant_text: str,
    reason: str,
    detail: str = "",
) -> None:
    turn_id = state.get("_current_turn_id")
    state.setdefault("history", []).append(
        {
            "role": "assistant",
            "content": assistant_text,
            "turn_id": turn_id,
            "turn_uid": state.get("_current_turn_uid"),
            "tag": "system/interrupted",
        }
    )
    finalize_turn(
        state,
        turn_id=turn_id if isinstance(turn_id, int) else None,
        status="interrupted",
        updated_at=_now_utc(),
        assistant_text=assistant_text,
        reason=reason if not detail else f"{reason}: {detail}",
    )
    state["assistant_text"] = ""
    state["review_text"] = ""
    state["last_agent"] = ""
    state["last_engine"] = ""
    state["updated_at"] = _now_utc()
    if isinstance(turn_id, int) and state.get("_running_turn_id") == turn_id:
        state.pop("_running_turn_id", None)


def _handle_transport_interruption(state: dict[str, Any], exc: BaseException) -> str:
    detail = str(exc).strip() or type(exc).__name__
    assistant_text = _transport_interruption_message(state)
    _record_interrupted_turn(
        state,
        assistant_text=assistant_text,
        reason="transport_interrupted",
        detail=detail,
    )
    state["_error_logged_to_history"] = True
    return assistant_text
