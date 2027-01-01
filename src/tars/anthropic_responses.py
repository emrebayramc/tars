"""Anthropic Messages API behind the Responses-shaped provider contract.

TARS consumes Responses requests, stream events and output items. This module
translates one request to the Messages API and the result back, so nothing
outside the provider layer knows which API served the turn. Anthropic has no
server-side response storage: callers never chain, and every request carries
its full input (see ``model_provider.supports_response_chaining``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import anthropic
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.completion_usage import CompletionUsage, PromptTokensDetails
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseReasoningItem,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseTextDeltaEvent,
    ResponseUsage,
)
from openai.types.responses.response_reasoning_item import Summary
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails

from tars import model_provider
from tars.llm_request_capture import RequestCapture

PROVIDER = "anthropic"
_CACHE = {"type": "ephemeral"}
# A breakpoint checks 20 blocks, itself included, and a replayed call is two blocks.
_CACHE_RESULT_SPACING = 10
# The API allows four breakpoints; the system prompt uses one.
_CACHE_RESULT_BREAKPOINTS = 3
_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
# Messages API thinking is always adaptive on current Claude models; effort is the control.
_THINKING = {"type": "adaptive", "display": "summarized"}
# Thinking shares max_tokens with the answer, so short auxiliary limits need headroom.
_MIN_COMPLETION_TOKENS = 4096
# Responses parameters with no Messages equivalent that never change the answer contract.
_IGNORED = {
    "store", "include", "prompt_cache_retention", "prompt_cache_key", "metadata",
    "truncation", "service_tier", "user", "stream_options", "drop_params",
    # Current Claude models reject sampling overrides; TARS sends them only as defaults.
    "temperature", "top_p",
}
# Mid-stream SSE errors arrive on an HTTP 200 response; their typed code names the status.
_ERROR_STATUS = {
    "invalid_request_error": 400, "rate_limit_error": 429, "api_error": 500,
    "overloaded_error": 529,
}


def _client(
    connection: dict[str, Any], *, model: str, timeout: Any, capture: RequestCapture | None,
) -> anthropic.Anthropic:
    options: dict[str, Any] = {}
    if capture is not None:
        options["http_client"] = anthropic.DefaultHttpxClient(
            timeout=timeout,
            event_hooks={"request": [lambda request: capture.record(request, model=model)]},
        )
    return anthropic.Anthropic(
        api_key=connection["api_key"], base_url=connection["api_base"],
        timeout=timeout, max_retries=0, **options,
    )


def _error(exc: anthropic.AnthropicError, *, model: str, api_key: str) -> model_provider.APIError:
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("type") if isinstance(error, dict) else None
    if status in (None, 200) and code in _ERROR_STATUS:
        status = _ERROR_STATUS[code]
    return model_provider._provider_error(
        str(exc), model=model, provider=PROVIDER, api_key=api_key, status=status, code=code,
        connection_error=isinstance(exc, anthropic.APIConnectionError),
    )


def _unsupported(what: str, model: str) -> model_provider.BadRequestError:
    return model_provider.BadRequestError(
        f"{what} is not supported by the Anthropic adapter", model=model,
        llm_provider=PROVIDER, status_code=400, code="unsupported_parameter",
    )


def _image(url: str) -> dict[str, Any]:
    if url.startswith("data:"):
        header, _, data = url.partition(",")
        media_type = header.removeprefix("data:").split(";", 1)[0]
        return {"type": "image", "source": {
            "type": "base64", "media_type": media_type, "data": data,
        }}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _content_blocks(content: Any, model: str) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content or []:
        kind = part.get("type")
        if kind in ("input_text", "output_text", "text"):
            if part.get("text"):
                blocks.append({"type": "text", "text": part["text"]})
        elif kind == "input_image":
            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                image_url = image_url.get("url")
            blocks.append(_image(str(image_url)))
        elif kind == "image_url":
            blocks.append(_image(str(part["image_url"]["url"])))
        else:
            raise _unsupported(f"Content part {kind!r}", model)
    return blocks


def _messages(items: Any, model: str) -> list[dict[str, Any]]:
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    turns: list[dict[str, Any]] = []

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": list(blocks)})

    for item in items:
        kind = item.get("type") or "message"
        if kind == "message":
            # Developer and system context is user-turn input; the cached system
            # prompt holds only the stable instructions.
            role = "assistant" if item.get("role") == "assistant" else "user"
            add(role, _content_blocks(item.get("content"), model))
        elif kind == "function_call":
            arguments = item.get("arguments") or "{}"
            add("assistant", [{
                "type": "tool_use", "id": item["call_id"], "name": item["name"],
                "input": json.loads(arguments) if isinstance(arguments, str) else arguments,
            }])
        elif kind == "function_call_output":
            output = item.get("output")
            add("user", [{
                "type": "tool_result", "tool_use_id": item["call_id"],
                "content": output if isinstance(output, str) else _content_blocks(output, model),
            }])
        elif kind == "reasoning":
            # Claude thinking is bound to its original conversation; TARS rebuilds
            # replay locally, so earlier thinking is omitted rather than resent.
            continue
        else:
            raise _unsupported(f"Input item {kind!r}", model)
    for turn in turns:
        if turn["role"] == "user":
            # Tool results must lead the user turn that answers tool calls.
            turn["content"].sort(key=lambda block: block["type"] != "tool_result")
    return turns


def _tools(tools: list[dict[str, Any]] | None, model: str) -> list[dict[str, Any]]:
    converted = []
    for tool in tools or []:
        if tool.get("type") != "function":
            raise _unsupported(f"Tool type {tool.get('type')!r}", model)
        schema = tool.get("parameters") or {"type": "object", "properties": {}}
        entry = {"name": tool["name"], "input_schema": schema}
        if tool.get("description"):
            entry["description"] = tool["description"]
        if tool.get("strict"):
            entry["strict"] = True
            entry["input_schema"] = anthropic.transform_schema(schema)
        converted.append(entry)
    return converted


def _tool_choice(choice: Any, parallel: Any, model: str) -> dict[str, Any] | None:
    if choice is None and parallel is not False:
        return None
    if choice in (None, "auto"):
        converted: dict[str, Any] = {"type": "auto"}
    elif choice == "none":
        converted = {"type": "none"}
    elif choice == "required":
        converted = {"type": "any"}
    elif isinstance(choice, dict) and choice.get("type") == "function":
        converted = {"type": "tool", "name": choice["name"]}
    else:
        raise _unsupported(f"tool_choice {choice!r}", model)
    if parallel is False and converted["type"] != "none":
        converted["disable_parallel_tool_use"] = True
    return converted


def _effort(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if value in ("none", "minimal"):
        return "low"
    return value if value in _EFFORTS else None


def _mark_tool_results_cached(messages: list[dict[str, Any]]) -> bool:
    """Put cache breakpoints on the newest tool result and at steps behind it.

    TARS appends per-call context after the results. Anthropic writes cache entries only
    at breakpoints, so one on that changing tail would never match the next call. The
    earlier ones reach the previous call's entry after a large parallel batch.
    """
    results = [
        block for message in messages for block in message["content"]
        if block["type"] == "tool_result" and block["content"]  # Empty text cannot be cached.
    ]
    for block in results[::-_CACHE_RESULT_SPACING][:_CACHE_RESULT_BREAKPOINTS]:
        block["cache_control"] = _CACHE
    return bool(results)


def messages_request(request: dict[str, Any], model: str) -> dict[str, Any]:
    """Translate Responses keyword arguments to Messages API parameters."""
    request = dict(request)
    if request.pop("previous_response_id", None):
        raise _unsupported("previous_response_id (Anthropic stores no responses)", model)
    for key in _IGNORED:
        request.pop(key, None)
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": int(request.pop("max_output_tokens", None) or 32000),
        "messages": _messages(request.pop("input", []), model),
        "thinking": _THINKING,
    }
    if not _mark_tool_results_cached(params["messages"]):
        # Without tool results, automatic caching marks the last block.
        params["cache_control"] = _CACHE
    instructions = request.pop("instructions", None)
    if instructions:
        params["system"] = [{"type": "text", "text": instructions, "cache_control": _CACHE}]
    tools = _tools(request.pop("tools", None), model)
    if tools:
        params["tools"] = tools
    tool_choice = _tool_choice(
        request.pop("tool_choice", None), request.pop("parallel_tool_calls", None), model,
    )
    if tool_choice and tools:
        params["tool_choice"] = tool_choice
    output_config: dict[str, Any] = {}
    reasoning = request.pop("reasoning", None)
    effort = _effort(reasoning.get("effort") if isinstance(reasoning, dict) else None)
    if effort:
        output_config["effort"] = effort
    text = request.pop("text", None) or {}
    output_format = text.get("format") if isinstance(text, dict) else None
    if isinstance(output_format, dict) and output_format.get("type") == "json_schema":
        output_config["format"] = {
            "type": "json_schema", "schema": anthropic.transform_schema(output_format["schema"]),
        }
    elif isinstance(output_format, dict) and output_format.get("type") not in (None, "text"):
        raise _unsupported(f"text.format {output_format.get('type')!r}", model)
    if output_config:
        params["output_config"] = output_config
    request.pop("stream", None)
    if request:
        raise _unsupported(f"Responses parameter(s) {sorted(request)}", model)
    return params


def _usage(usage: Any) -> ResponseUsage:
    cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    written = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    # Responses input_tokens counts cached input; Messages reports the three parts apart.
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0) + cached + written
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    return ResponseUsage.model_construct(
        input_tokens=input_tokens,
        input_tokens_details=InputTokensDetails.model_construct(cached_tokens=cached),
        output_tokens=output_tokens,
        output_tokens_details=OutputTokensDetails.model_construct(reasoning_tokens=0),
        total_tokens=input_tokens + output_tokens,
    )


def _output_items(message: Any) -> list[Any]:
    calls = any(block.type == "tool_use" for block in message.content)
    items: list[Any] = []
    for index, block in enumerate(message.content):
        if block.type == "thinking":
            items.append(ResponseReasoningItem.model_construct(
                id=f"rs_{message.id}_{index}", type="reasoning", status="completed",
                summary=[Summary.model_construct(type="summary_text", text=block.thinking)]
                if block.thinking else [],
            ))
        elif block.type == "text":
            items.append(ResponseOutputMessage.model_construct(
                id=f"msg_{message.id}_{index}", type="message", role="assistant",
                status="completed",
                # Text beside tool calls is public progress commentary by protocol.
                phase="commentary" if calls else None,
                content=[ResponseOutputText.model_construct(
                    type="output_text", text=block.text, annotations=[],
                )],
            ))
        elif block.type == "tool_use":
            items.append(ResponseFunctionToolCall.model_construct(
                id=f"fc_{block.id}", type="function_call", call_id=block.id,
                name=block.name, arguments=json.dumps(block.input), status="completed",
            ))
    return items


def _response(message: Any, configured_model: str) -> Response:
    return Response.model_construct(
        id=message.id, object="response", created_at=time.time(), model=configured_model,
        status="completed", output=_output_items(message), usage=_usage(message.usage),
        error=None, incomplete_details=None, parallel_tool_calls=True,
        tool_choice="auto", tools=[],
    )


def _raise_for_stop(message: Any, model: str) -> None:
    if message.stop_reason == "max_tokens":
        raise model_provider.ResponseOutputLimitError(
            "Provider response incomplete: max_output_tokens", model=model,
            llm_provider=PROVIDER, code="max_output_tokens", usage=_usage(message.usage),
        )
    if message.stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        explanation = getattr(details, "explanation", None) or "Claude declined the request"
        raise model_provider.ContentPolicyViolationError(
            explanation, model=model, llm_provider=PROVIDER, code="refusal",
        )
    if message.stop_reason == "model_context_window_exceeded":
        raise model_provider.BadRequestError(
            "Provider response incomplete: model_context_window_exceeded", model=model,
            llm_provider=PROVIDER, status_code=400, code="context_length_exceeded",
        )


def _stream_events(stream: Any, configured_model: str, model: str) -> Iterator[Any]:
    sequence = 0
    message_id = ""
    blocks: dict[int, Any] = {}
    arguments: dict[int, str] = {}

    def event(cls: Any, **fields: Any) -> Any:
        nonlocal sequence
        sequence += 1
        return cls.model_construct(sequence_number=sequence, **fields)

    for raw in stream:
        kind = raw.type
        if kind == "message_start":
            message_id = raw.message.id
        elif kind == "content_block_start":
            block = raw.content_block
            blocks[raw.index] = block
            if block.type == "tool_use":
                arguments[raw.index] = ""
                yield event(
                    ResponseOutputItemAddedEvent, type="response.output_item.added",
                    output_index=raw.index, item=ResponseFunctionToolCall.model_construct(
                        id=f"fc_{block.id}", type="function_call", call_id=block.id,
                        name=block.name, arguments="", status="in_progress",
                    ),
                )
        elif kind == "content_block_delta":
            delta = raw.delta
            if delta.type == "text_delta":
                yield event(
                    ResponseTextDeltaEvent, type="response.output_text.delta",
                    item_id=f"msg_{message_id}_{raw.index}", output_index=raw.index,
                    content_index=0, delta=delta.text, logprobs=[],
                )
            elif delta.type == "thinking_delta":
                yield event(
                    ResponseReasoningSummaryTextDeltaEvent,
                    type="response.reasoning_summary_text.delta",
                    item_id=f"rs_{message_id}_{raw.index}", output_index=raw.index,
                    summary_index=0, delta=delta.thinking,
                )
            elif delta.type == "input_json_delta":
                arguments[raw.index] += delta.partial_json
                yield event(
                    ResponseFunctionCallArgumentsDeltaEvent,
                    type="response.function_call_arguments.delta",
                    item_id=f"fc_{blocks[raw.index].id}", output_index=raw.index,
                    delta=delta.partial_json,
                )
        elif kind == "content_block_stop" and raw.index in arguments:
            block = blocks[raw.index]
            yield event(
                ResponseFunctionCallArgumentsDoneEvent,
                type="response.function_call_arguments.done", item_id=f"fc_{block.id}",
                output_index=raw.index, name=block.name,
                arguments=arguments[raw.index] or "{}",
            )
    message = stream.get_final_message()
    _raise_for_stop(message, model)
    response = _response(message, configured_model)
    for index, item in enumerate(response.output):
        yield event(
            ResponseOutputItemDoneEvent, type="response.output_item.done",
            output_index=index, item=item,
        )
    yield event(ResponseCompletedEvent, type="response.completed", response=response)


def responses(
    request: dict[str, Any], *, configured_model: str, capture: RequestCapture | None,
) -> Any:
    """Serve one Responses-shaped request (streaming or not) from the Messages API."""
    model = configured_model.split("/", 1)[1]
    connection = model_provider.connection_kwargs(configured_model, {
        key: request.pop(key, None) for key in ("api_key", "api_base", "api_version")
    })
    timeout = request.pop("force_timeout", None)
    stream = bool(request.get("stream"))
    params = messages_request(request, model)
    client = _client(connection, model=model, timeout=timeout, capture=capture)
    api_key = connection["api_key"]
    if stream:
        def events() -> Iterator[Any]:
            try:
                with client.messages.stream(**params) as message_stream:
                    yield from _stream_events(message_stream, configured_model, model)
            except anthropic.AnthropicError as exc:
                raise _error(exc, model=model, api_key=api_key) from exc
            finally:
                client.close()

        return events()
    try:
        with client.messages.stream(**params) as message_stream:
            message = message_stream.get_final_message()
    except anthropic.AnthropicError as exc:
        raise _error(exc, model=model, api_key=api_key) from exc
    finally:
        client.close()
    _raise_for_stop(message, model)
    return _response(message, configured_model)


def completion(
    request: dict[str, Any], *, configured_model: str, capture: RequestCapture | None,
) -> ChatCompletion:
    """Serve one Chat Completions-shaped auxiliary request from the Messages API."""
    model = configured_model.split("/", 1)[1]
    connection = model_provider.connection_kwargs(configured_model, {
        key: request.pop(key, None) for key in ("api_key", "api_base", "api_version")
    })
    timeout = request.pop("force_timeout", None)
    system: list[str] = []
    turns: list[dict[str, Any]] = []
    for message in request.pop("messages"):
        if message["role"] in ("system", "developer"):
            system.append(message["content"])
            continue
        role = "assistant" if message["role"] == "assistant" else "user"
        blocks = _content_blocks(message["content"], model)
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        elif blocks:
            turns.append({"role": role, "content": blocks})
    limit = request.pop("max_completion_tokens", None) or request.pop("max_tokens", None)
    params: dict[str, Any] = {
        "model": model, "messages": turns, "thinking": _THINKING,
        "max_tokens": max(int(limit or 0), _MIN_COMPLETION_TOKENS),
        "output_config": {"effort": _effort(request.pop("reasoning_effort", None)) or "low"},
    }
    if system:
        params["system"] = "\n\n".join(system)
    response_format = request.pop("response_format", None) or {}
    if response_format.get("type") == "json_schema":
        params["output_config"]["format"] = {
            "type": "json_schema",
            "schema": anthropic.transform_schema(response_format["json_schema"]["schema"]),
        }
    elif response_format.get("type") not in (None, "text", "json_object"):
        # json_object has no Messages equivalent; its callers already ask for JSON in the prompt.
        raise _unsupported(f"response_format {response_format.get('type')!r}", model)
    request.pop("max_tokens", None)
    for key in _IGNORED | {"reasoning_effort"}:
        request.pop(key, None)
    if request:
        raise _unsupported(f"Chat Completions parameter(s) {sorted(request)}", model)
    client = _client(connection, model=model, timeout=timeout, capture=capture)
    try:
        message = client.messages.create(**params)
    except anthropic.AnthropicError as exc:
        raise _error(exc, model=model, api_key=connection["api_key"]) from exc
    finally:
        client.close()
    if message.stop_reason == "refusal":
        _raise_for_stop(message, model)
    usage = _usage(message.usage)
    text = "".join(block.text for block in message.content if block.type == "text")
    return ChatCompletion.model_construct(
        id=message.id, object="chat.completion", created=int(time.time()),
        model=configured_model,
        choices=[Choice.model_construct(
            index=0, finish_reason="length" if message.stop_reason == "max_tokens" else "stop",
            message=ChatCompletionMessage.model_construct(role="assistant", content=text),
        )],
        usage=CompletionUsage.model_construct(
            prompt_tokens=usage.input_tokens, completion_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            prompt_tokens_details=PromptTokensDetails.model_construct(
                cached_tokens=usage.input_tokens_details.cached_tokens,
            ),
        ),
    )
