"""Carry a text-only Qwen response into a typed terminal-only model step."""
from __future__ import annotations

from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.context.response_chaining import ChainResetReason, reset_response_chain_candidate
from tars.agentic.turn.run_loop_helpers import response_refusal_text
from tars.runtime_context import turn_scratch


def review_batch_for_response(state, model, output, content, terminal_only):
    if terminal_only or turn_scratch(state).get("_terminal_control_repair_only"):
        return None
    from tars.agentic.pull_requests.pr_review_profile import terminal_review_snapshot_batch
    from tars.agentic.terminal.terminal_transport import terminal_review_content

    review_content = terminal_review_content(model, output, content)
    return terminal_review_snapshot_batch(state, review_content) if review_content is not None else None


def review_snapshot_validation_tools(advertised_tools):
    """The server-generated snapshot has its own schema; dispatch checks live capability."""
    if any(tool.get("name") == "GetPullRequestSnapshot" for tool in advertised_tools):
        return advertised_tools
    from tars.agentic.tools.tool_definitions import TOOL_DEFINITIONS_RESPONSES

    return [tool for tool in TOOL_DEFINITIONS_RESPONSES
            if tool["name"] == "GetPullRequestSnapshot"]


def should_enter_terminal_phase(
    model, terminal_only, function_calls, content, response, review_batch, state,
):
    from tars.agentic.terminal.terminal_transport import uses_terminal_tool
    from tars.turn_steering import steering_pending

    return (
        uses_terminal_tool(model) and not terminal_only and not function_calls
        and review_batch is None and bool(content.strip())
        and getattr(response, "status", None) == "completed"
        and not response_refusal_text(getattr(response, "output", []) or [])
        and not turn_scratch(state).get("_terminal_control_repair_only")
        and not steering_pending(state)
    )


def should_process_terminal_response(state, model, output, function_calls, review_batch, terminal_only):
    from tars.agentic.terminal.terminal_transport import has_terminal_call

    return review_batch is None and (
        terminal_only or turn_scratch(state).get("_terminal_control_repair_only")
        or has_terminal_call(model, output) or not function_calls
    )


def terminal_phase_input(state, user_text, answer, chain_mode):
    reset_response_chain_candidate(
        state, reason=ChainResetReason.PRIMARY_PROGRESS, mode=chain_mode,
    )
    scratch = turn_scratch(state)
    scratch["_response_chaining_next_input"] = "full_replay"
    scratch["_terminal_only_answer"] = answer
    return _build_iteration_input(state, user_text)
