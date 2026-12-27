from __future__ import annotations

import json
import logging
from typing import Any

from tars.agentic.model.llm_runtime import model_failure_message
from tars.agentic.usage.execution_budget import filter_legacy_execution_budget_questions
from tars.model_provider import APIError, ModelConfigurationError
from tars.server.session_view import project_tool_approval

_log = logging.getLogger("tars.server")


def terminal_error_payload(state: dict[str, Any], text: str) -> dict[str, Any]:
    return {
        "text": text,
        "turn_id": state.get("_current_turn_id"),
        "turn_uid": state.get("_current_turn_uid"),
    }


def terminal_error_event(state: dict[str, Any], text: str) -> dict[str, str]:
    return {"event": "error", "data": json.dumps(terminal_error_payload(state, text))}


def _last_assistant_message(
    state: dict[str, Any],
    *,
    turn_id: int | None = None,
) -> dict[str, Any] | None:
    history = state.get("history") or []
    for message in reversed(history):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if turn_id is not None and message.get("turn_id") != turn_id:
            continue
        return message
    return None


def _turn_uid_for_id(state: dict[str, Any], turn_id: Any) -> str:
    for turn in reversed(state.get("turns") or []):
        if not isinstance(turn, dict) or turn.get("turn_id") != turn_id:
            continue
        turn_uid = turn.get("turn_uid")
        if isinstance(turn_uid, str) and turn_uid.strip():
            return turn_uid
    return ""


def last_assistant_terminal_payload(
    *,
    state: dict[str, Any],
    session_id: str,
    sessions: list[dict[str, Any]],
    turn_id: int | None = None,
) -> dict[str, Any] | None:
    """Build the same terminal SSE payload from a saved assistant turn."""

    last_assistant = _last_assistant_message(state, turn_id=turn_id)
    if not last_assistant:
        return None

    last_assistant = project_tool_approval(state, last_assistant)
    text = str(last_assistant.get("content") or "").strip()
    if not text:
        return None

    extras = last_assistant.get("extras")

    payload: dict[str, Any] = {
        "text": text,
        "session_id": session_id,
        "sessions": sessions,
        "mode": state.get("_mode", "execute"),
    }
    turn_id_value = last_assistant.get("turn_id", state.get("_current_turn_id"))
    if turn_id_value is not None:
        payload["turn_id"] = turn_id_value
    turn_uid = last_assistant.get("turn_uid")
    if not isinstance(turn_uid, str) or not turn_uid.strip():
        turn_uid = _turn_uid_for_id(state, turn_id_value)
    if turn_uid:
        payload["turn_uid"] = turn_uid
        # A preserved answer can accompany rejected terminal controls. Report
        # failure without publishing raw diagnostic or model control data.
        turn = next((item for item in reversed(state.get("turns") or [])
                     if item.get("turn_uid") == turn_uid and item.get("turn_id") == turn_id_value), {})
        failure = (turn.get("extras") or {}).get("terminal_failure")
        if turn.get("status") in {"failed", "interrupted", "cancelled"} or (
            isinstance(failure, dict) and failure.get("turn_uid") == turn_uid
        ):
            payload["ok"] = False

    if isinstance(extras, dict):
        if isinstance(extras.get("tool_availability"), list):
            payload["tool_availability"] = extras["tool_availability"]
        assessment = extras.get("delivery_assessment")
        if isinstance(assessment, dict):
            payload["delivery_assessment"] = assessment
        next_action = extras.get("next_action")
        if (isinstance(next_action, dict) and isinstance(next_action.get("kind"), str)
                and next_action["kind"] in {"execute", "wait", "input"}):
            payload["next_action"] = next_action
        selected_work = extras.get("selected_work")
        if isinstance(selected_work, dict):
            payload["selected_work"] = selected_work
        approval = extras.get("approval")
        if approval:
            payload["approval"] = approval
            payload["always_folders"] = extras.get("always_folders", [])
        questions = filter_legacy_execution_budget_questions(extras.get("questions"))
        if questions:
            payload["questions"] = questions
            questions_preamble = extras.get("questions_preamble")
            if isinstance(questions_preamble, str) and questions_preamble.strip():
                payload["questions_preamble"] = questions_preamble.strip()

    return payload


def terminal_payload_json(
    payload: dict[str, Any] | None,
    *,
    fallback_text: str,
    session_id: str,
    mode: str,
) -> str:
    """Serialize a terminal payload with a minimal fallback that cannot hang SSE."""

    if payload is None:
        payload = {"text": fallback_text, "session_id": session_id, "mode": mode}
    try:
        return json.dumps(payload)
    except Exception:
        _log.exception("Failed to JSON-serialize terminal payload; using minimal fallback.")
    fallback = {"text": fallback_text or "", "session_id": session_id, "mode": mode}
    try:
        return json.dumps(fallback)
    except Exception:
        _log.exception("Fallback terminal serialization failed; using static minimal payload.")
        return json.dumps({"text": "assistant finished", "session_id": session_id})


def assistant_exception_text(exc: BaseException) -> str:
    if isinstance(exc, (APIError, ModelConfigurationError)):
        return model_failure_message(exc)
    if str(exc):
        return f"ERROR: {type(exc).__name__}: {exc}"
    return f"ERROR: {type(exc).__name__}"


def terminal_assistant_payload_if_ready(
    *,
    state: dict[str, Any],
    session_id: str,
    sessions: list[dict[str, Any]],
    turn_id: int | None = None,
) -> dict[str, Any] | None:
    """Return a terminal payload when the saved history proves the turn ended.

    The persisted terminal assistant entry is authoritative. Stale live-stream
    bookkeeping such as old pending tool batches must
    not keep a reconnecting watch stream open forever after the turn is no
    longer in flight.
    """

    from tars.server.turn_admission import pending_chat_admission

    if (pending_chat_admission(state) is not None
            or state.get("_turn_in_flight") or state.get("_turn_completion_pending")
            or state.get("_terminal_persistence_error")):
        return None
    if turn_id is None:
        history = state.get("history") or []
        if not history or not isinstance(history[-1], dict):
            return None
        if history[-1].get("role") != "assistant":
            return None
    return last_assistant_terminal_payload(
        state=state,
        session_id=session_id,
        sessions=sessions,
        turn_id=turn_id,
    )
