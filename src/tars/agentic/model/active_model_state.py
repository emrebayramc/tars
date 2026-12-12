from __future__ import annotations

from typing import Any

from tars.agentic.context.response_chaining import recover_response_chain_after_model_handoff


def _short_model_name(model: str) -> str:
    text = (model or "").strip()
    if not text:
        return ""
    if "/" in text:
        return text.split("/", 1)[1]
    return text


def update_active_model_state(
    state: dict[str, Any],
    *,
    model: str,
    iteration: int | None = None,
    reasoning_effort: str | None = None,
) -> None:
    reasoning_effort = str(reasoning_effort or "").strip()
    runtime: dict[str, Any] = {
        "turn_id": state.get("_current_turn_id"),
        "model": model,
        "display_name": _short_model_name(model),
    }
    if reasoning_effort:
        runtime["reasoning_effort"] = reasoning_effort
    if isinstance(iteration, int) and iteration > 0:
        runtime["iteration"] = iteration

    previous = state.get("_active_model_runtime")
    if isinstance(previous, dict) and previous == runtime:
        return
    previous_model = previous.get("model") if isinstance(previous, dict) else None
    if previous_model and previous_model != model:
        recover_response_chain_after_model_handoff(
            state, from_model=str(previous_model), to_model=model
        )

    state["_active_model_runtime"] = runtime
    state["_active_model_version"] = int(state.get("_active_model_version") or 0) + 1
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()


def clear_active_model_state(state: dict[str, Any]) -> None:
    if not state.get("_active_model_runtime"):
        return
    state.pop("_active_model_runtime", None)
    state["_active_model_version"] = int(state.get("_active_model_version") or 0) + 1
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()


def active_model_payload(state: dict[str, Any]) -> dict[str, Any]:
    runtime = state.get("_active_model_runtime")
    if not isinstance(runtime, dict):
        runtime = {}
    payload: dict[str, Any] = {
        "version": int(state.get("_active_model_version") or 0),
    }
    model = runtime.get("model") or state.get("_session_model")
    if isinstance(model, str) and model.strip():
        payload["model"] = model
        payload["display_name"] = runtime.get("display_name") or _short_model_name(model)
    reasoning_effort = runtime.get("reasoning_effort")
    if isinstance(reasoning_effort, str) and reasoning_effort.strip():
        payload["reasoning_effort"] = reasoning_effort
    turn_id = runtime.get("turn_id")
    if isinstance(turn_id, int):
        payload["turn_id"] = turn_id
    iteration = runtime.get("iteration")
    if isinstance(iteration, int):
        payload["iteration"] = iteration
    return payload
