"""Direct OpenAI/Azure OpenAI/Anthropic calls for the TARS runtime.

Keep provider configuration and error translation here; turn orchestration,
retry policy, evidence and usage accounting belong to their existing owners.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import openai

from tars.llm_request_capture import RequestCapture, current_request_capture
from tars.llm_utils import supported_reasoning_effort


class APIError(Exception):
    def __init__(
        self, message: str, *, model: str = "", llm_provider: str = "",
        status_code: int | None = None, code: str | None = None, usage: Any = None,
    ) -> None:
        super().__init__(message)
        self.model = model
        self.llm_provider = llm_provider
        self.status_code = status_code
        self.code = code
        self.usage = usage


class ModelConfigurationError(RuntimeError):
    pass


def embedding_model() -> str:
    """Return the configured embedding model; TARS ships no default."""
    model = os.environ.get("TARS_EMBEDDING_MODEL", "").strip()
    if not model:
        raise ModelConfigurationError(
            "Embeddings require TARS_EMBEDDING_MODEL "
            "(for example openai/text-embedding-3-small)"
        )
    if model.startswith("anthropic/"):
        raise ModelConfigurationError(
            "Anthropic has no embeddings API; set TARS_EMBEDDING_MODEL to an openai/ "
            "or azure/ embedding model"
        )
    return model


def supports_response_chaining(configured_model: str) -> bool:
    """Whether the provider stores responses for `previous_response_id` continuation."""
    # Local OpenAI-compatible servers accept previous_response_id but keep no history.
    return not configured_model.startswith(("anthropic/", "local/"))


def bills_cache_writes_on_replay(configured_model: str) -> bool:
    """Whether full replays make an edited prompt prefix a billed cache write."""
    return configured_model.startswith("anthropic/")


def connection_kwargs(configured_model: str, supplied: dict[str, Any] | None = None) -> dict:
    """One provider configuration path for parent calls and worker readiness."""
    values = supplied or {}
    if configured_model.startswith("anthropic/"):
        key = values.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ModelConfigurationError(f"{configured_model} requires ANTHROPIC_API_KEY")
        return {
            "api_key": key,
            "api_base": values.get("api_base") or os.environ.get("ANTHROPIC_BASE_URL"),
        }
    if configured_model.startswith("local/"):
        endpoint = values.get("api_base") or os.environ.get("TARS_LOCAL_BASE_URL")
        if not endpoint:
            raise ModelConfigurationError(
                f"{configured_model} requires TARS_LOCAL_BASE_URL "
                "(for example http://localhost:11434/v1 for Ollama)"
            )
        # Local servers ignore the key; the OpenAI client only requires one.
        key = values.get("api_key") or os.environ.get("TARS_LOCAL_API_KEY") or "local"
        return {"api_key": key, "api_base": endpoint}
    if configured_model.startswith("qwencloud/"):
        key = (
            values.get("api_key")
            or os.environ.get("QWEN_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )
        endpoint = (
            values.get("api_base")
            or os.environ.get("QWEN_API_BASE")
            or os.environ.get("OPENAI_BASE_URL")
        )
        if not key or not endpoint:
            raise ModelConfigurationError(
                "QwenCloud requires an API key and OpenAI-compatible base URL; set "
                "QWEN_API_KEY/QWEN_API_BASE or OPENAI_API_KEY/OPENAI_BASE_URL"
            )
        return {"api_key": key, "api_base": endpoint}
    if configured_model.startswith("azure/"):
        key = values.get("api_key") or os.environ.get("AZURE_OPENAI_API_KEY")
        endpoint = values.get("api_base") or os.environ.get("AZURE_OPENAI_ENDPOINT")
        version = values.get("api_version") or os.environ.get("AZURE_OPENAI_API_VERSION")
        if not (key or _azure_ad_token()) or not endpoint or not version:
            raise ModelConfigurationError(
                f"{configured_model} requires AZURE_OPENAI_API_KEY (or a Microsoft Entra ID "
                "token in AZURE_OPENAI_AD_TOKEN), AZURE_OPENAI_ENDPOINT and "
                "AZURE_OPENAI_API_VERSION"
            )
        return {"api_key": key, "api_base": endpoint, "api_version": version}
    key = values.get("api_key") or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ModelConfigurationError(f"{configured_model} requires OPENAI_API_KEY")
    return {
        "api_key": key,
        "api_base": values.get("api_base") or os.environ.get("OPENAI_BASE_URL"),
    }


def _azure_ad_token() -> str | None:
    """A Microsoft Entra ID access token for Azure OpenAI, used when no API key is set."""
    return (os.environ.get("AZURE_OPENAI_AD_TOKEN") or "").strip() or None


def connection_for(configured_model: str, client_connection: dict[str, Any] | None = None) -> dict:
    """Resolve a model connection; client-supplied credentials apply only to qwencloud/."""
    return connection_kwargs(
        configured_model,
        client_connection if configured_model.startswith("qwencloud/") else None,
    )


class BadRequestError(APIError):
    pass


class RateLimitError(APIError):
    pass


class ContentPolicyViolationError(APIError):
    pass


class ResponseOutputLimitError(APIError):
    pass


class InternalServerError(APIError):
    pass


class APIConnectionError(APIError):
    pass


class ServiceUnavailableError(APIError):
    pass


exceptions = SimpleNamespace(
    APIError=APIError,
    BadRequestError=BadRequestError,
    RateLimitError=RateLimitError,
    ContentPolicyViolationError=ContentPolicyViolationError,
    ResponseOutputLimitError=ResponseOutputLimitError,
    InternalServerError=InternalServerError,
    APIConnectionError=APIConnectionError,
    ServiceUnavailableError=ServiceUnavailableError,
)


def _translate_error(
    exc: openai.OpenAIError, *, model: str, azure: bool, api_key: str = "",
) -> APIError:
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    if not code and isinstance(body, dict):
        code = body.get("code")
        if not code and isinstance(body.get("error"), dict):
            code = body["error"].get("code")
    return _provider_error(
        str(exc), model=model, provider="azure" if azure else "openai", api_key=api_key,
        status=status, code=code, connection_error=isinstance(exc, openai.APIConnectionError),
    )


def _provider_error(
    message: str, *, model: str, provider: str, api_key: str,
    status: int | None = None, code: str | None = None, connection_error: bool = False,
) -> APIError:
    if api_key:
        message = message.replace(api_key, "[redacted]")
    code = code if isinstance(code, str) else None
    normalized_code = (code or "").lower()
    error_details = f"{message} {normalized_code}".lower()
    if connection_error:
        error_type = APIConnectionError
    elif status == 429 or (
        status is None and normalized_code in {"rate_limit_exceeded", "insufficient_capacity"}
    ) or (
        status == 400 and (
            code in {"rate_limit_exceeded", "insufficient_capacity"}
            or "maximum usage size allowed during peak load" in error_details
        )
    ):
        error_type = RateLimitError
    elif normalized_code in {
        "content_filter", "content_policy_violation", "responsibleaipolicyviolation",
        "image_content_policy_violation",
    } or (
        status == 400 and any(
            marker in error_details for marker in ("content_policy", "content_filter")
        )
    ):
        error_type = ContentPolicyViolationError
    elif status == 400:
        error_type = BadRequestError
    elif status == 503:
        error_type = ServiceUnavailableError
    elif (isinstance(status, int) and status >= 500) or (
        status is None and normalized_code == "server_error"
    ):
        error_type = InternalServerError
    else:
        error_type = APIError
    safe_code = code.replace(api_key, "[redacted]") if code and api_key else code
    return error_type(
        message, model=model, llm_provider=provider, status_code=status, code=safe_code,
    )


def _raise_for_response_failure(
    response: Any, status: str | None, *, model: str, azure: bool, api_key: str,
) -> None:
    if status == "failed":
        error = getattr(response, "error", None)
        code = getattr(error, "code", None)
        message = getattr(error, "message", None) or "Provider response failed"
    elif status == "incomplete":
        code = getattr(getattr(response, "incomplete_details", None), "reason", None)
        message = f"Provider response incomplete: {code}" if code else "Provider response incomplete"
        if code == "max_output_tokens":
            raise ResponseOutputLimitError(
                message, model=model, llm_provider="azure" if azure else "openai",
                code=code, usage=getattr(response, "usage", None),
            )
    else:
        return
    raise _provider_error(
        message, model=model, provider="azure" if azure else "openai", api_key=api_key,
        code=code,
    )


def _client(
    kwargs: dict[str, Any], capture: RequestCapture | None = None,
) -> tuple[openai.OpenAI, str, bool]:
    capture = capture or current_request_capture.get()
    configured_model = str(kwargs.pop("model"))
    azure = configured_model.startswith("azure/")
    model = (
        configured_model.split("/", 1)[1]
        if azure or configured_model.startswith(("openai/", "qwencloud/", "local/"))
        else configured_model
    )
    connection = connection_kwargs(configured_model, {
        key: kwargs.pop(key, None) for key in ("api_key", "api_base", "api_version")
    })
    timeout = kwargs.pop("force_timeout", None)
    kwargs.pop("drop_params", None)
    http_options = {}
    if capture is not None:
        http_options["http_client"] = openai.DefaultHttpxClient(
            timeout=timeout,
            event_hooks={"request": [lambda request: capture.record(request, model=model)]},
        )
    if azure:
        credential = (
            {"api_key": connection["api_key"]} if connection["api_key"]
            else {"azure_ad_token": _azure_ad_token()}
        )
        client = openai.AzureOpenAI(
            **credential, azure_endpoint=connection["api_base"],
            api_version=connection["api_version"],
            timeout=timeout,
            max_retries=0,
            **http_options,
        )
    else:
        client = openai.OpenAI(
            api_key=connection["api_key"], base_url=connection["api_base"],
            timeout=timeout,
            max_retries=0,
            **http_options,
        )
    return client, model, azure


def _anthropic_adapter():
    try:
        from tars import anthropic_responses
    except ImportError as exc:
        raise ModelConfigurationError(
            "anthropic/ models require the anthropic extra: uv sync --extra anthropic"
        ) from exc
    return anthropic_responses


def _schema_forced_tool(request: dict[str, Any]) -> str | None:
    """Serve `tool_choice="required"` for one tool through an output schema.

    Local servers ignore tool_choice but enforce a text schema as a grammar, so
    the schema is the only way to guarantee the forced call.
    """
    tools = request.get("tools") or []
    if (request.get("tool_choice") != "required" or len(tools) != 1
            or tools[0].get("type") != "function"):
        return None
    tool = request.pop("tools")[0]
    request.pop("tool_choice")
    request["text"] = {"format": {
        "type": "json_schema", "name": tool["name"], "strict": True,
        "schema": tool.get("parameters") or {"type": "object", "properties": {}},
    }}
    return tool["name"]


def _as_forced_call(response: Any, name: str) -> Any:
    """Return the schema-constrained message as the forced function call it stands for."""
    from openai.types.responses import ResponseFunctionToolCall

    messages = [item for item in response.output if item.type == "message"]
    arguments = "".join(
        part.text for item in messages for part in item.content if part.type == "output_text"
    )
    if not arguments.strip():
        return response
    call = ResponseFunctionToolCall(
        id=f"fc_{response.id}", type="function_call", call_id=f"call_{response.id}",
        name=name, arguments=arguments, status="completed",
    )
    output = [item for item in response.output if item.type != "message"] + [call]
    return response.model_copy(update={"output": output})


def responses(*, request_capture: RequestCapture | None = None, **kwargs: Any) -> Any:
    request = dict(kwargs)
    configured_model = str(request.pop("model", "") or "")
    if configured_model.startswith("anthropic/"):
        return _anthropic_adapter().responses(
            request, configured_model=configured_model,
            capture=request_capture or current_request_capture.get(),
        )
    forced_tool = (
        _schema_forced_tool(request) if configured_model.startswith("local/") else None
    )
    request["model"] = configured_model
    qwencloud = str(request.get("model") or "").startswith("qwencloud/")
    client, model, azure = _client(request, request_capture)
    reasoning = request.get("reasoning")
    if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str):
        request["reasoning"] = {
            **reasoning, "effort": supported_reasoning_effort(model, reasoning["effort"]),
        }
    if qwencloud:
        request.pop("prompt_cache_retention", None)
        request.setdefault("store", True)
        text = request.get("text")
        if isinstance(text, dict):
            # QwenCloud nests JSON Schema configuration and has no text verbosity field.
            text = {key: value for key, value in text.items() if key != "verbosity"}
            output_format = text.get("format")
            if isinstance(output_format, dict) and output_format.get("type") == "json_schema":
                text["format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        key: value for key, value in output_format.items() if key != "type"
                    },
                }
            if text:
                request["text"] = text
            else:
                request.pop("text", None)
    try:
        result = client.responses.create(model=model, **request)
    except openai.OpenAIError as exc:
        client.close()
        raise _translate_error(exc, model=model, azure=azure, api_key=client.api_key) from exc
    if request.get("stream"):
        def events():
            try:
                for event in result:
                    event_type = getattr(event, "type", None)
                    if event_type in {"response.failed", "response.incomplete"}:
                        _raise_for_response_failure(
                            getattr(event, "response", None), event_type.removeprefix("response."),
                            model=model, azure=azure, api_key=client.api_key,
                        )
                    if event_type == "error":
                        raise _provider_error(
                            getattr(event, "message", None) or "Provider stream reported an error",
                            model=model, provider="azure" if azure else "openai",
                            api_key=client.api_key,
                            code=getattr(event, "code", None),
                        )
                    if forced_tool and event_type == "response.completed":
                        event = event.model_copy(
                            update={"response": _as_forced_call(event.response, forced_tool)},
                        )
                    yield event
            except openai.OpenAIError as exc:
                raise _translate_error(exc, model=model, azure=azure, api_key=client.api_key) from exc
            finally:
                result.close()
                client.close()

        return events()
    try:
        _raise_for_response_failure(
            result, getattr(result, "status", None), model=model, azure=azure, api_key=client.api_key,
        )
        return _as_forced_call(result, forced_tool) if forced_tool else result
    finally:
        client.close()


def probe_model_connection(
    configured_model: str, *, request_capture: RequestCapture | None = None,
    supplied: dict[str, str] | None = None,
) -> None:
    """Confirm the selected deployment supports its runtime response contract."""
    from tars.agentic.terminal.terminal_transport import uses_terminal_tool

    connection = connection_kwargs(configured_model, supplied)
    if uses_terminal_tool(configured_model):
        from tars.agentic.model.model_readiness import probe_terminal_connection

        probe_terminal_connection(
            configured_model, request_capture=request_capture, supplied=connection,
        )
        return
    result = responses(
        request_capture=request_capture,
        model=configured_model,
        input="Reply OK.",
        # Room for adaptive thinking on providers where it cannot be disabled.
        max_output_tokens=1024,
        reasoning={"effort": "low"},
        force_timeout=30,
        stream=False,
        **connection,
    )
    if (not getattr(result, "id", None)
            or getattr(result, "status", None) != "completed"
            or not str(getattr(result, "output_text", "") or "").strip()):
        raise ModelConfigurationError(
            f"{configured_model} did not return a completed text response"
        )


def completion(*, request_capture: RequestCapture | None = None, **kwargs: Any) -> Any:
    request = dict(kwargs)
    configured_model = str(request.get("model") or "")
    if configured_model.startswith("anthropic/"):
        request.pop("model")
        return _anthropic_adapter().completion(
            request, configured_model=configured_model,
            capture=request_capture or current_request_capture.get(),
        )
    client, model, azure = _client(request, request_capture)
    if isinstance(request.get("reasoning_effort"), str):
        request["reasoning_effort"] = supported_reasoning_effort(model, request["reasoning_effort"])
    try:
        return client.chat.completions.create(model=model, **request)
    except openai.OpenAIError as exc:
        raise _translate_error(exc, model=model, azure=azure, api_key=client.api_key) from exc
    finally:
        client.close()


def embedding(*, request_capture: RequestCapture | None = None, **kwargs: Any) -> Any:
    request = dict(kwargs)
    client, model, azure = _client(request, request_capture)
    try:
        return client.embeddings.create(model=model, **request)
    except openai.OpenAIError as exc:
        raise _translate_error(exc, model=model, azure=azure, api_key=client.api_key) from exc
    finally:
        client.close()
