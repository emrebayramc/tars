from __future__ import annotations

import random
import time
from typing import Any

from tars import model_provider
from tars.agentic.model.llm_runtime import (
    _emit_progress_if_possible,
    _is_quota_exhausted,
    _is_rate_limit_exception,
)
from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated


class TurnModelCancelledError(Exception):
    """The turn was invalidated while its provider call was pending."""


def wait_for_turn_retry(state: dict[str, Any], turn_ref: object, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not _turn_was_invalidated(state, turn_ref):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.1, remaining))
    return False


def wait_for_rate_limit(state: dict[str, Any], turn_ref: object, attempt: int) -> bool:
    seconds = 15 * (2 ** attempt)
    _emit_progress_if_possible(
        state, f"The model provider's usage limit was reached. Trying again in {seconds} seconds…",
    )
    return wait_for_turn_retry(state, turn_ref, seconds)


__all__ = ["is_retryable_provider_api_error", "retry_backoff_seconds"]


def retry_backoff_seconds(
    attempt: int,
    *,
    base_seconds: float = 0.75,
    max_seconds: float = 12.0,
    jitter_seconds: float = 0.25,
) -> float:
    """Exponential backoff with bounded random jitter for retryable LLM failures."""
    exp = min(max_seconds, base_seconds * (2 ** max(0, attempt - 1)))
    jitter = random.uniform(0.0, max(0.0, jitter_seconds))
    return min(max_seconds, exp + jitter)


def is_retryable_provider_api_error(exc: BaseException) -> bool:
    """Treat transient provider failures (429/5xx/network) as retryable."""

    if _is_quota_exhausted(exc):
        return False
    if _is_rate_limit_exception(exc):
        return True
    if isinstance(exc, (model_provider.APIConnectionError, model_provider.InternalServerError)):
        return True
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int) and (status_code == 429 or 500 <= status_code < 600):
        return True

    detail = str(exc).lower()
    transient_markers = (
        "server_error",
        "server had an error processing your request",
        "rate limit",
        "too many requests",
        "timeout",
        "timed out",
        "temporarily unavailable",
        "service unavailable",
        "connection reset",
        "disconnect/reset before headers",
        "connection termination",
        "upstream connect error",
        "connection closed",
        "peer closed connection",
        "incomplete chunked read",
        "server disconnected",
        "remoteprotocolerror",
        "overloaded",
    )
    return any(marker in detail for marker in transient_markers)
