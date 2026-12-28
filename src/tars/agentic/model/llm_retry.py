from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from tars import model_provider
from tars.agentic.model.llm_runtime import (
    _emit_progress_if_possible,
    _is_quota_exhausted,
    _is_rate_limit_exception,
)
from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

_log = logging.getLogger("tars.agentic")
_CONNECTION_WAIT_SECONDS = 300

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


def wait_for_connection(
    state: dict[str, Any], turn_ref: object, model: str, api_base: str | None, attempt: int,
) -> bool:
    """Wait until the provider's address answers again. False when cancelled or it stays away."""
    address = api_base or (
        "https://api.anthropic.com" if model.startswith("anthropic/") else "https://api.openai.com"
    )
    deadline = time.monotonic() + _CONNECTION_WAIT_SECONDS
    _emit_progress_if_possible(
        state, "No connection to the model provider. Waiting for it to come back…",
    )
    pause = 2 ** attempt
    while wait_for_turn_retry(state, turn_ref, pause):
        try:
            # Any answer will do: this only asks whether the address can be reached.
            httpx.get(address, timeout=3)
        except httpx.TransportError as exc:
            if time.monotonic() >= deadline:
                _log.warning("model provider still unreachable, giving up: %s", exc)
                return False
            pause = 2
            continue
        _emit_progress_if_possible(state, "The connection is back. Continuing…")
        return True
    return False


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
