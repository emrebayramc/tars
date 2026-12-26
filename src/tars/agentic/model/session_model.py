from __future__ import annotations

import os
from typing import Any

from tars.agentic.context.response_chaining import recover_response_chain_after_model_handoff
from tars.agentic.model.active_model_state import clear_active_model_state
from tars.agentic.model.model_catalog import default_model
from tars.agentic.model.task_posture import default_reasoning_effort
from tars.runtime_context import turn_scratch

SESSION_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def configured_session_models() -> tuple[str, ...]:
    """Models offered for sessions: TARS_SESSION_MODELS, else TARS_AGENTIC_MODEL."""
    raw = os.environ.get("TARS_SESSION_MODELS", "")
    models = tuple(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))
    return models or (default_model(),)


def available_session_models(qwen_connection: dict[str, str] | None = None) -> tuple[str, ...]:
    """Configured models; QwenCloud entries need a (possibly client-supplied) connection."""
    from tars.model_provider import ModelConfigurationError, connection_kwargs

    available = []
    for model in configured_session_models():
        if model.startswith("qwencloud/"):
            try:
                connection_kwargs(model, qwen_connection)
            except ModelConfigurationError:
                continue
        available.append(model)
    return tuple(available)


def normalize_session_model(value: Any, qwen_connection: dict[str, str] | None = None) -> str:
    """Validate the model selected when an interactive session is created."""
    model = str(value or "").strip()
    if not model:
        raise ValueError("model is required when creating a session")
    if model not in available_session_models(qwen_connection):
        raise ValueError("model is not enabled on this backend")
    return model


def session_model_for_state(state: dict[str, Any] | None) -> str:
    """Return the effective pinned model without rewriting a persisted selection."""
    return str((state or {}).get("_session_model") or "").strip()


def set_session_model(
    state: dict[str, Any], value: Any, qwen_connection: dict[str, str] | None = None,
) -> str:
    """Set a session model once; replacing or clearing it is not permitted."""
    model = normalize_session_model(value, qwen_connection)
    existing = str(state.get("_session_model") or "").strip()
    if existing and existing != model:
        raise ValueError("session model is immutable")
    state["_session_model"] = model
    return model


def change_session_model(
    state: dict[str, Any], value: Any, qwen_connection: dict[str, str] | None = None,
) -> str:
    """Change an idle session's pin; the next turn replays local history on the new model."""
    model = normalize_session_model(value, qwen_connection)
    previous = session_model_for_state(state) or str(state.get("_agentic_model") or "")
    if previous == model and state.get("_session_model"):
        return model
    state["_session_model"] = model
    recover_response_chain_after_model_handoff(state, from_model=previous, to_model=model)
    turn_scratch(state).pop("_response_chaining_next_input", None)
    state.pop("_agentic_model", None)
    clear_active_model_state(state)
    return model


def normalize_session_effort(value: Any) -> str:
    """Validate the reasoning effort chosen for a session."""
    if value not in SESSION_EFFORTS:
        raise ValueError(f"effort must be one of: {', '.join(SESSION_EFFORTS)}")
    return value


def session_effort(state: dict[str, Any]) -> str:
    """The effort chosen for this session, else the backend's default."""
    return state.get("_session_effort") or default_reasoning_effort()


__all__ = [
    "SESSION_EFFORTS",
    "available_session_models",
    "change_session_model",
    "configured_session_models",
    "normalize_session_effort",
    "normalize_session_model",
    "session_effort",
    "session_model_for_state",
    "set_session_model",
]
