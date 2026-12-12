from __future__ import annotations

import json

import httpx
import openai
import pytest

from tars import model_provider
from tars.agentic.model.llm_retry import is_retryable_provider_api_error
from tars.agentic.model.responses_stream import consume_stream


def test_native_stream_delivers_tool_calls_to_agent_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    response = {
        "id": "resp_tool", "object": "response", "created_at": 1,
        "model": "gpt-test", "status": "completed", "parallel_tool_calls": False,
        "tool_choice": "auto", "tools": [],
        "output": [{
            "type": "function_call", "id": "item_1", "call_id": "call_1",
            "name": "Read", "arguments": '{"path":"app.py"}', "status": "completed",
        }],
        "usage": {"input_tokens": 12, "output_tokens": 8, "total_tokens": 20},
    }
    body = (
        'event: response.function_call_arguments.done\n'
        'data: {"type":"response.function_call_arguments.done",'
        '"item_id":"item_1","output_index":0,"name":"Read",'
        '"arguments":"{\\"path\\":\\"app.py\\"}"}\n\n'
        'event: response.completed\n'
        f'data: {json.dumps({"type": "response.completed", "response": response})}\n\n'
    )
    original_client = openai.AzureOpenAI

    def make_client(**kwargs):
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                200, headers={"content-type": "text/event-stream"}, text=body,
            )
        )
        return original_client(**kwargs, http_client=httpx.Client(transport=transport))

    monkeypatch.setattr(model_provider.openai, "AzureOpenAI", make_client)
    progress: list[dict[str, str]] = []
    result = consume_stream(
        {
            "model": "azure/gpt-test", "input": [{"role": "user", "content": "Read app.py"}],
            "stream": True, "api_key": "test", "api_base": "https://example.invalid/",
            "api_version": "2024-12-01-preview",
        },
        progress.append, 30,
    )
    assert result.output[0].call_id == "call_1"
    assert result.output[0].arguments == '{"path":"app.py"}'
    assert result.usage.input_tokens == 12

    def make_error_client(status_code: int, code: str):
        def client(**kwargs):
            transport = httpx.MockTransport(
                lambda _request: httpx.Response(
                    status_code, json={"error": {"code": code, "message": "Rejected"}},
                )
            )
            return original_client(**kwargs, http_client=httpx.Client(transport=transport))
        return client

    for status_code, code, expected_error in (
        (429, "rate_limit_exceeded", model_provider.RateLimitError),
        (400, "content_filter", model_provider.ContentPolicyViolationError),
    ):
        monkeypatch.setattr(
            model_provider.openai, "AzureOpenAI", make_error_client(status_code, code),
        )
        with pytest.raises(expected_error) as raised:
            model_provider.completion(
                model="azure/gpt-test", messages=[{"role": "user", "content": "Hi"}],
                api_key="test", api_base="https://example.invalid/",
                api_version="2024-12-01-preview",
            )
        assert raised.value.status_code == status_code

    def disconnect(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    def make_disconnect_client(**kwargs):
        return original_client(
            **kwargs, http_client=httpx.Client(transport=httpx.MockTransport(disconnect)),
        )

    monkeypatch.setattr(model_provider.openai, "AzureOpenAI", make_disconnect_client)
    with pytest.raises(model_provider.APIConnectionError) as raised:
        model_provider.completion(
            model="azure/gpt-test", messages=[{"role": "user", "content": "Hi"}],
            api_key="test", api_base="https://example.invalid/",
            api_version="2024-12-01-preview",
        )
    assert is_retryable_provider_api_error(raised.value)
    assert is_retryable_provider_api_error(model_provider.APIError(
        "upstream connect error or disconnect/reset before headers",
        model="azure/gpt-test", llm_provider="azure", status_code=None,
    ))
