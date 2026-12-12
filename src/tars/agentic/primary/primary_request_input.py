"""Choose provider continuity and admit one primary request before recording its attempt."""
from tars.agentic.context.chain_replay import _bounded_auto_disabled_replay
from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.context.response_chain_input import cross_turn_incremental_input
from tars.agentic.context.response_chaining import (
    ChainResetReason,
    record_chain_call_telemetry,
    record_response_chain_use,
    reset_response_chain_candidate,
    response_chain_candidate,
)
from tars.agentic.model.request_admission import admit_primary_request
from tars.agentic.turn.turn_state import _apply_replay_pressure_budget_if_needed
from tars.runtime_context import turn_scratch


def prepare_primary_request(
    state, *, model, requested_output, instructions, input_snapshot, original_input,
    tools, response_format, user_text, iteration, attempt, chain_mode,
    expected_steering_ids=None,
):
    previous, reason = response_chain_candidate(
        state, current_turn_id=state.get("_current_turn_id"), current_model=model, mode=chain_mode,
    )
    scratch = turn_scratch(state)
    if not previous and scratch.get("_response_chaining_next_input") == "tool_outputs":
        input_snapshot = _build_iteration_input(state, user_text)
        scratch["_response_chaining_next_input"] = "full_replay"
        rebuild = (
            _bounded_auto_disabled_replay if reason is ChainResetReason.AUTO_DISABLED
            else _apply_replay_pressure_budget_if_needed
        )
        if reason is not ChainResetReason.PROVIDER_CONTEXT_PRESSURE:
            input_snapshot = rebuild(
                state, instructions=instructions, input_items=input_snapshot, user_text=user_text,
            )
    if previous and iteration == 1 and not scratch.get("_response_chaining_next_input"):
        chain = state.get("_response_chaining") or {}
        input_snapshot = cross_turn_incremental_input(
            original_input, user_text, state=state,
            required_tool_call_ids=list(chain.get("required_tool_call_ids") or []),
        )
        scratch["_response_chaining_next_input"] = "user_message"
    incremental = scratch.get("_response_chaining_next_input") in ("tool_outputs", "user_message")
    admitted = admit_primary_request(
        state, model=model, requested_output=requested_output, instructions=instructions,
        input_snapshot=input_snapshot, tools=tools, response_format=response_format,
        user_text=user_text, chained=bool(previous) and incremental,
        handoff=reason is ChainResetReason.PROVIDER_CONTEXT_PRESSURE, chain_mode=chain_mode,
    )
    if (expected_steering_ids is not None
            and admitted.prepared_input.steering_ids != expected_steering_ids):
        from tars.turn_steering import STEERING_PENDING

        return STEERING_PENDING
    if admitted.rebuilt:
        previous, reason = None, ChainResetReason.PROVIDER_CONTEXT_PRESSURE
    elif previous and not incremental:
        previous, reason = None, ChainResetReason.PRESSURE_BUDGET_CHANGED
    if previous:
        record_response_chain_use(state, response_id=previous, iteration=iteration, mode=chain_mode)
    elif reason not in (None, ChainResetReason.DISABLED, ChainResetReason.TURN_START):
        reset_response_chain_candidate(state, reason=reason, mode=chain_mode)
    event = record_chain_call_telemetry(
        state, turn_id=state.get("_current_turn_id"), iteration=iteration, attempt=attempt,
        chained=bool(previous),
        next_input=str(scratch.get("_response_chaining_next_input") or "full_replay"),
        skip_reason=None if previous else reason, previous_response_id=previous,
    )
    return admitted, previous, event
