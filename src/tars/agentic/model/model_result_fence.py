"""Fence model responses against current user authority before admitting their tools."""
from __future__ import annotations

from uuid import uuid4

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.turn_steering import STEERING_PENDING, steering_ids, steering_pending


def call_model_with_origin(call, state, **kwargs):
    from tars.agentic.objective.objective_result_fence import (
        capture_origin,
        preserve_observation,
        require_origin,
    )
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

    turn_ref = kwargs.get("turn_ref", state.get("_turn_token"))
    if _turn_was_invalidated(state, turn_ref):
        return None
    expected_ids = kwargs.get("expected_steering_ids")
    if expected_ids is not None and tuple(steering_ids(state)) != expected_ids:
        return STEERING_PENDING
    cached = (state.get("_objective_compatibility") or {}).get("revision")
    origin = capture_origin(
        state, f"model:{uuid4()}", allow_pending_answer_only=True, primary_context=True,
    )
    primary = origin.get("primary_authority") if origin is not None else None
    if primary is not None and state.get("_primary_prompt_authority") != primary:
        if steering_pending(state):
            return STEERING_PENDING
        raise ObjectiveRuntimeError("revision_conflict", "model prompt request/policy scope changed")
    if origin is not None and primary is None and cached != origin["revision"]:
        raise ObjectiveRuntimeError(
            "revision_conflict", "model prompt revision changed before dispatch",
        )
    if primary is not None:
        admitted_ids = tuple(origin.get("steering_message_ids", []))
        if expected_ids is not None and expected_ids != admitted_ids:
            return STEERING_PENDING
        kwargs["expected_steering_ids"] = admitted_ids
    kwargs["turn_ref"] = turn_ref
    response = call(state, **kwargs)
    if _turn_was_invalidated(state, turn_ref):
        return None
    if response is STEERING_PENDING:
        return response
    try:
        require_origin(state, origin)
    except ObjectiveRuntimeError as error:
        preserve_observation(
            state, {"content": getattr(response, "output", response)}, origin, str(error),
        )
        if origin is not None and origin.get("steering_message_ids", []) != steering_ids(state):
            return STEERING_PENDING
        raise
    state["_objective_model_origin"] = origin
    return response
