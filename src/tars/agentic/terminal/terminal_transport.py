"""Provider-specific transport for the same primary terminal decision."""
from __future__ import annotations

from typing import Any

from tars.agentic.turn.run_loop_helpers import response_function_call_records

TERMINAL_TOOL_NAME = "FinishTurn"
TERMINAL_TOOL_INSTRUCTIONS = (
    "Report the terminal decision with FinishTurn, not JSON in an assistant message. "
    "Put the complete user-facing answer in its answer argument. Call it alone, "
    "after receiving the results of other tools. It applies the supplied terminal "
    "contract; working continues this turn. When calling ordinary tools, include "
    "a brief ordinary assistant message before the calls in the same response "
    "at the start and at meaningful milestones in longer work. This text is "
    "public commentary, not private reasoning. Do not repeat the final answer "
    "outside FinishTurn."
)


def uses_terminal_tool(model: str) -> bool:
    # Qwen text-schema constraints do not cover multimodal input. Local servers
    # (Ollama, LM Studio, vLLM) apply a text schema as a grammar over the whole
    # output, which leaves no way to emit a tool call.
    return model.startswith(("qwencloud/", "local/"))


def terminal_request_kwargs(
    model: str, *, text_format: dict[str, Any],
    tools: list[dict[str, Any]] | None, instructions: str,
) -> dict[str, Any]:
    if not uses_terminal_tool(model):
        return {"text": text_format, "tools": tools, "instructions": instructions}
    return {
        "instructions": instructions + "\n\n" + TERMINAL_TOOL_INSTRUCTIONS,
        "tools": [*(tools or []), {
            "type": "function",
            "name": TERMINAL_TOOL_NAME,
            "description": "Publish the answer and commit the typed terminal decision.",
            "parameters": text_format["format"]["schema"],
        }],
        "tool_choice": "auto" if tools else "required",
    }


def has_terminal_call(model: str, output: list[Any]) -> bool:
    return uses_terminal_tool(model) and any(
        call["name"] == TERMINAL_TOOL_NAME
        for call in response_function_call_records(output)
    )


def _terminal_tool_call(output: list[Any]) -> dict[str, Any] | None:
    calls = response_function_call_records(output)
    if len(calls) != 1 or calls[0]["name"] != TERMINAL_TOOL_NAME:
        return None
    call = calls[0]
    if not call["call_id"] or call["status"] not in {None, "completed"}:
        return None
    if not isinstance(call["arguments"], str) or not call["arguments"].strip():
        return None
    return call


def terminal_tool_content(output: list[Any]) -> str:
    call = _terminal_tool_call(output)
    if call is None:
        raise ValueError(
            "FinishTurn must be the only tool call, with completed arguments and a call_id"
        )
    return call["arguments"]


def terminal_presentation_content(output: list[Any], message_content: str) -> str:
    """Preserve an unambiguous answer without admitting its control envelope."""
    calls = [
        call for call in response_function_call_records(output)
        if call["name"] == TERMINAL_TOOL_NAME
    ]
    if (len(calls) == 1 and isinstance(calls[0]["arguments"], str)
            and calls[0]["arguments"].strip()):
        return calls[0]["arguments"]
    return message_content


def terminal_review_content(model: str, output: list[Any], content: str) -> str | None:
    if not response_function_call_records(output):
        return content
    call = _terminal_tool_call(output) if uses_terminal_tool(model) else None
    return call["arguments"] if call is not None else None
