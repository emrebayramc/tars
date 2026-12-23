"""Resolve one model connection and record its readiness for a live turn."""
from __future__ import annotations

import os

from tars import model_provider
from tars.agentic.turn.turn_outcome import record_execution_event
from tars.runtime_context import turn_resources


_VERBOSITY = ("low", "medium", "high")


def default_verbosity() -> str:
    """Text verbosity for model responses: TARS_DEFAULT_VERBOSITY, else medium."""
    value = os.environ.get("TARS_DEFAULT_VERBOSITY", "").strip().lower()
    return value if value in _VERBOSITY else "medium"


def response_verbosity(state, effort, iteration):
    return (
        "low" if effort == "low" and iteration == 1
        and not state.get("_turn_function_chain") else default_verbosity()
    )


def model_connection_for_iteration(state, model, effort, iteration):
    try:
        connection = model_provider.connection_for(model, turn_resources(state).qwen_connection)
    except model_provider.ModelConfigurationError as error:
        record_execution_event(
            state, "model_configuration_failed", model=model, status="blocked",
            error_type=type(error).__name__, error_detail=str(error),
        )
        raise
    if iteration == 1:
        record_execution_event(
            state, "model_started", model=model, reasoning_effort=effort, iteration=iteration,
        )
    return connection
