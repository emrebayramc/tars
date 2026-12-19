"""Choose continuation input after tool results, including nonexecuted argument errors."""
from __future__ import annotations

from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.context.response_chaining import ChainResetReason, response_chain_candidate
from tars.agentic.evidence.tool_evidence import _tool_results_as_function_outputs
from tars.agentic.turn.turn_state import _apply_replay_pressure_budget_if_needed
from tars.runtime_context import turn_scratch


def next_tool_input(
    state, batch, results, *, user_text, model, instructions, chain_mode, force_replay=False,
):
    from tars.agentic.pull_requests.pr_review_profile import resume_review_after_fix

    turn_scratch(state).pop("_terminal_contract_repair_input", None)
    resume_review_after_fix(state)
    candidate = None
    reason = None
    if not force_replay:
        candidate, reason = response_chain_candidate(
            state, current_turn_id=state.get("_current_turn_id")
            if isinstance(state.get("_current_turn_id"), int) else None,
            current_model=model, mode=chain_mode,
        )
    if candidate:
        items = _tool_results_as_function_outputs(batch, results, state)
        turn_scratch(state)["_response_chaining_next_input"] = "tool_outputs"
        return items
    items = _build_iteration_input(state, user_text)
    turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
    if reason is ChainResetReason.PROVIDER_CONTEXT_PRESSURE:
        return items
    return _apply_replay_pressure_budget_if_needed(
        state, instructions=instructions, input_items=items, user_text=user_text,
    )
