"""Classify public response text before tool execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tars.agentic.terminal.terminal_transport import has_terminal_call, uses_terminal_tool
from tars.agentic.turn.run_loop_helpers import extract_function_calls, extract_response_text
from tars.agentic.turn.turn_commentary import publish_unstreamed_commentary


def extract_turn_response(
    state: dict[str, Any], output: list[Any], model: str, iteration: int,
    emit: Callable[[dict[str, Any]], None], first_commentary_message: int,
) -> tuple[list[Any], str]:
    function_calls = extract_function_calls(output)
    content = extract_response_text(
        output,
        on_commentary=lambda message_id, text: publish_unstreamed_commentary(
            state, iteration, message_id, text, emit, first_commentary_message,
        ),
        unphased_commentary=(
            uses_terminal_tool(model) and bool(function_calls)
            and not has_terminal_call(model, output)
        ),
    )
    return function_calls, content
