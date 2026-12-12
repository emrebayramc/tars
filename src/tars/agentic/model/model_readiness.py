"""Check the Qwen terminal contract using the runtime's local replay protocol."""
from __future__ import annotations

import json

from tars import model_provider
from tars.agentic.terminal.terminal_decision import TerminalDecision, terminal_decision
from tars.agentic.terminal.terminal_schema import terminal_response_text_format
from tars.agentic.terminal.terminal_transport import terminal_request_kwargs, terminal_tool_content
from tars.agentic.turn.run_loop_helpers import response_function_call_records

_OBSERVATION_TOOL = {
    "type": "function",
    "name": "ReadinessObservation",
    "description": "Read the local readiness observation; takes no arguments.",
    "parameters": {
        "type": "object", "properties": {}, "required": [], "additionalProperties": False,
    },
}


def probe_terminal_connection(model, *, request_capture=None, supplied=None):
    from tars.model_provider import ModelConfigurationError

    expected = TerminalDecision(answer="OK", status="completed")
    contract = terminal_request_kwargs(
        model, text_format=terminal_response_text_format(verbosity="low"),
        tools=[_OBSERVATION_TOOL],
        instructions=(
            "This is a model readiness check, not a workspace task. First call "
            "ReadinessObservation. After its result, report this exact decision "
            "through the supplied terminal contract:\n" + expected.model_dump_json()
        ),
    )
    kwargs = {
        **(supplied or {}), **contract,
        "model": model, "request_capture": request_capture,
        "max_output_tokens": 4096, "reasoning": {"effort": "medium"},
        "force_timeout": 30, "stream": False,
    }

    def receive(**request):
        response = model_provider.responses(**{**kwargs, **request})
        if (not getattr(response, "id", None)
                or getattr(response, "status", None) != "completed"):
            raise ModelConfigurationError(f"{model} did not complete the readiness response")
        return response

    initial_input = [{
        "role": "user",
        "content": "Read the readiness observation before reporting the terminal decision.",
    }]
    try:
        first = receive(
            input=initial_input,
            tools=[_OBSERVATION_TOOL],
            tool_choice="required",
        )
        calls = response_function_call_records(first.output)
        if (len(calls) != 1 or calls[0]["name"] != _OBSERVATION_TOOL["name"]
                or not calls[0]["call_id"]
                or calls[0]["status"] not in {None, "completed"}):
            raise ValueError("readiness observation was not a single identified tool call")
        arguments = calls[0]["arguments"]
        if not isinstance(arguments, str) or json.loads(arguments) != {}:
            raise ValueError("readiness observation returned unexpected arguments")
        response = receive(
            input=[
                *initial_input,
                {
                    "type": "function_call", "name": calls[0]["name"],
                    "arguments": arguments, "call_id": calls[0]["call_id"],
                },
                {
                    "type": "function_call_output", "call_id": calls[0]["call_id"],
                    "output": '{"ready":true}',
                },
            ],
            tools=contract["tools"][-1:],
            tool_choice="required",
        )
        decision = terminal_decision(terminal_tool_content(response.output))
        if decision != expected:
            raise ValueError("readiness terminal decision did not match the requested contract")
    except (ValueError, RuntimeError, TimeoutError) as error:
        raise ModelConfigurationError(
            f"{model} failed the tool-to-terminal readiness contract: {error}"
        ) from error
