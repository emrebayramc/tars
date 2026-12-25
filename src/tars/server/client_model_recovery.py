"""Resume client-credential model turns without persisting provider secrets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from tars import model_provider
from tars.agentic.model.session_model import session_model_for_state
from tars.runtime_context import turn_resources
from tars.server.restart_resume_policy import (
    can_resume_model_call,
    resume_attempts_for_current_turn,
)
from tars.server.session_store import (
    save_session,
    session_persistence_authority,
    session_write_lock,
)

_WAITING = "waiting_for_model_credentials"


def client_model_selected(state: dict[str, Any]) -> bool:
    return session_model_for_state(state).startswith("qwencloud/")


def bind_client_model_connection(
    state: dict[str, Any], connection: dict[str, str] | None,
) -> None:
    turn_resources(state).qwen_connection = connection
    if client_model_selected(state):
        state["_client_model_resume_support"] = {
            "turn_id": state.get("_current_turn_id"),
            "enabled": bool(connection and connection.get("client_model_resume") == "1"),
        }


def client_model_resume_supported(state: dict[str, Any]) -> bool:
    support = state.get("_client_model_resume_support")
    return (
        isinstance(support, dict)
        and support.get("turn_id") == state.get("_current_turn_id")
        and support.get("enabled") is True
    )


def client_model_connection_needed(state: dict[str, Any]) -> bool:
    if not client_model_selected(state):
        return False
    model = session_model_for_state(state)
    try:
        model_provider.connection_kwargs(model, turn_resources(state).qwen_connection)
    except model_provider.ModelConfigurationError:
        return True
    return False


def suspend_client_model_resume(state: dict[str, Any]) -> None:
    state["_restart_resume_recovery"] = {
        "status": _WAITING,
        "turn_id": state.get("_current_turn_id"),
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    message = "Waiting for the IDE to reconnect with the selected model credentials."
    progress = turn_resources(state).on_progress
    if callable(progress):
        progress(message)
    else:
        state["_progress_lines"] = [message]


def client_model_resume_suspended(state: dict[str, Any]) -> bool:
    recovery = state.get("_restart_resume_recovery")
    return (
        isinstance(recovery, dict)
        and recovery.get("status") == _WAITING
        and recovery.get("turn_id") == state.get("_current_turn_id")
        and bool(state.get("_turn_in_flight"))
        and not state.get("_tool_calls_pending")
    )


def release_client_model_connection(state: dict[str, Any]) -> None:
    if client_model_resume_suspended(state):
        state.pop("_restart_resume_recovery", None)
    turn_resources(state).qwen_connection = None


def start_model_call_recovery(
    ctx: Any, sid: str, state: dict[str, Any], *, signal_loop: Any = None,
) -> bool:
    if client_model_connection_needed(state) and client_model_resume_supported(state):
        suspend_client_model_resume(state)
        save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
        return False
    return _start_model_call_resume(ctx, sid, state, signal_loop=signal_loop)


def resume_with_client_model_connection(
    ctx: Any, sid: str, state: dict[str, Any], connection: dict[str, str],
    *, signal_loop: Any = None,
) -> bool:
    with session_write_lock(sid):
        if not client_model_resume_suspended(state) or not can_resume_model_call(state):
            return False
        model_provider.connection_kwargs(session_model_for_state(state), connection)
        turn_resources(state).qwen_connection = dict(connection)
        started = False
        try:
            started = _start_model_call_resume(
                ctx, sid, state, signal_loop=signal_loop,
            )
            return started
        finally:
            if not started:
                turn_resources(state).qwen_connection = None


def _start_model_call_resume(
    ctx: Any, sid: str, state: dict[str, Any], *, signal_loop: Any,
) -> bool:
    from tars.server.session_recovery import _spawn_resume_worker

    with session_persistence_authority(state) as allowed:
        if not allowed:
            return False
        previous_attempts = state.get("_restart_resume_attempts")
        state["_restart_resume_attempts"] = {
            "turn_id": state.get("_current_turn_id"),
            "count": resume_attempts_for_current_turn(state) + 1,
        }
        recovery = state.get("_restart_resume_recovery")
        was_waiting = isinstance(recovery, dict) and recovery.get("status") == _WAITING
        if was_waiting:
            recovery["status"] = "resuming"
    saved = False
    started = False
    try:
        # A crashed model call must consume an attempt before the worker starts.
        save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
        saved = True
        with session_persistence_authority(state) as allowed:
            if allowed:
                started = _spawn_resume_worker(
                    ctx, sid, state, signal_loop=signal_loop, mode="model_call",
                )
        return started
    finally:
        if not started:
            with session_persistence_authority(state) as allowed:
                if allowed:
                    if previous_attempts is None:
                        state.pop("_restart_resume_attempts", None)
                    else:
                        state["_restart_resume_attempts"] = previous_attempts
                    if was_waiting:
                        recovery["status"] = _WAITING
            if saved:
                save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
