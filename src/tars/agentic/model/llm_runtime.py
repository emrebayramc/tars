from __future__ import annotations

import os
import re
from typing import Any

import httpcore
import httpx

from tars import model_provider
from tars.llm_utils import is_reasoning_model
from tars.runtime_context import turn_resources

_LLM_STREAM_RETRY_EXCEPTIONS: tuple[type[BaseException], ...] = (
    TimeoutError,
    RuntimeError,
    ConnectionError,
    OSError,
    httpcore.ReadError,
    httpcore.WriteError,
    httpcore.ProtocolError,
    httpx.TransportError,
)


def _turn_failed_on_llm_stream(turn: dict[str, Any]) -> bool:
    """Typed failure recorded where the stream-failure terminal text is produced."""
    failure = (turn.get("extras") or {}).get("failure")
    return turn.get("status") == "failed" and isinstance(failure, dict) and failure.get("stage") == "llm_stream"


def _should_inherit_prior_tool_chain(
    status: object,
    reason: str,
    stream_failure: bool,
    user_text: str,
    *,
    transition_intent: str = "unclassified",
    question_pause: bool = False,
) -> bool:
    """Apply the classifier's semantic transition to mechanical replay eligibility."""

    del reason, user_text
    if question_pause:
        return True
    if transition_intent != "continuation":
        return False
    if status == "failed":
        return stream_failure
    return status == "interrupted"


def _responses_reasoning_payload(model: str, effort: str) -> dict[str, Any]:
    if effort == "none":
        return {"effort": "none"}
    payload: dict[str, Any] = {"effort": effort}
    if is_reasoning_model(model):
        payload["summary"] = "auto"
    return payload


def _timeout() -> int:
    return int(os.environ.get("TARS_AGENTIC_TIMEOUT_SECONDS") or "240")


def _max_stream_timeouts_per_turn() -> int:
    """Cap stream-timeouts per turn so a flaky model can't burn 30 min thrashing.

    Each timeout costs `_timeout()+30s` (default 270s). A longer per-call
    timeout is deliberate: shrinking replay to make calls finish faster evicts
    the model's working set and triggers the re-read storm (100+ turns) seen in
    a real session. A single slow-but-complete
    call beats dozens of fast-but-amnesiac ones. Default of 3 still bounds a
    genuinely flaky stream before we surface a clear error to the user.
    """
    raw = (os.environ.get("TARS_MAX_STREAM_TIMEOUTS_PER_TURN") or "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return 3


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    """Walk causes, contexts, and provider wrapper exceptions."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        cur = pending.pop(0)
        if id(cur) in seen:
            continue
        chain.append(cur)
        seen.add(id(cur))
        for candidate in (
            cur.__cause__,
            cur.__context__,
            getattr(cur, "original_exception", None),
        ):
            if isinstance(candidate, BaseException):
                pending.append(candidate)
    return chain


def _is_llm_stream_failure(exc: BaseException) -> bool:
    """Recognise a broken stream for replay and non-stream recovery."""
    transport_type_names = {
        "RemoteProtocolError",
        "ReadError",
        "WriteError",
        "ProtocolError",
        "TransportError",
    }
    stream_markers = (
        "response.completed event",
        "response_protocol_incomplete",
        "incomplete chunked read",
        "peer closed connection",
        "server disconnected",
        "connection reset",
        "connection closed",
        "remoteprotocolerror",
    )
    for item in _iter_exception_chain(exc):
        if isinstance(item, TimeoutError):
            return True
        name = type(item).__name__
        module = type(item).__module__
        if name in transport_type_names and (
            module.startswith("httpcore") or module.startswith("httpx")
        ):
            return True
        text = str(item).lower()
        if any(marker in text for marker in stream_markers) and (
            "stream" in text
            or "chunk" in text
            or "connection" in text
            or "protocol" in text
            or "peer" in text
        ):
            return True
    return False


def _short_exception_for_user(exc: BaseException, *, limit: int = 360) -> str:
    text = re.sub(r"\s+", " ", str(exc)).strip()
    detail = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    if len(detail) <= limit:
        return detail
    return detail[: limit - 1].rstrip() + "…"


def model_failure_reason(exc: BaseException) -> str:
    """Say what a failed model call means and what to do."""
    model = getattr(exc, "model", "") or "the model"
    status = getattr(exc, "status_code", None)
    if isinstance(exc, model_provider.ModelConfigurationError):
        return f"The model isn't set up. {exc}"
    if status in (401, 403):
        text = (
            f"The model provider refused access to {model}. Check the provider's API key: choose "
            "Help > Set Up TARS in the app, or edit the server's .env file and restart the server."
        )
    elif status == 404:
        text = f"The model provider doesn't have {model}. Check the model name in Settings."
    elif _is_quota_exhausted(exc):
        text = (
            f"Your account with the model provider has no usage left for {model}. Check its plan and billing, "
            "or choose another model."
        )
    elif isinstance(exc, model_provider.RateLimitError):
        text = f"The model provider's usage limit for {model} was reached. Wait a little, then try again."
    elif isinstance(exc, (model_provider.APIConnectionError, OSError, httpx.TransportError)):
        text = (
            "TARS couldn't get a reply from the model provider. Check your internet connection and the "
            "provider's address, then try again."
        )
    elif isinstance(exc, (model_provider.InternalServerError, model_provider.ServiceUnavailableError)):
        text = "The model provider is having problems. Try again in a few minutes."
    else:
        text = f"The model provider couldn't handle the request to {model}."
    return text


def model_failure_message(exc: BaseException) -> str:
    """The reason a model call failed, then what the provider said."""
    text = f"ERROR: {model_failure_reason(exc)}"
    if isinstance(exc, model_provider.ModelConfigurationError):
        return text
    return f"{text}\n\nDetails: {_short_exception_for_user(exc)}"


def _is_quota_exhausted(exc: BaseException) -> bool:
    """The account has nothing left to spend. Unlike a rate limit, waiting does not help."""
    return any(getattr(item, "code", None) == "insufficient_quota" for item in _iter_exception_chain(exc))


def _is_rate_limit_exception(exc: BaseException) -> bool:
    if _is_quota_exhausted(exc):
        return False
    for item in _iter_exception_chain(exc):
        if isinstance(item, model_provider.exceptions.RateLimitError):
            return True
        status_code = getattr(item, "status_code", None)
        if isinstance(status_code, int) and status_code == 429:
            return True
        code = getattr(item, "code", None)
        if isinstance(code, str) and code in {"rate_limit_exceeded", "insufficient_capacity"}:
            return True
        text = str(item).lower()
        if any(marker in text for marker in (
            "too many requests", "rate limit", "ratelimit",
            "maximum usage size allowed during peak load",
        )):
            return True
    return False


def _emit_progress_if_possible(state: dict[str, Any], text: str) -> None:
    cb = turn_resources(state).on_progress
    if callable(cb):
        cb(text)
