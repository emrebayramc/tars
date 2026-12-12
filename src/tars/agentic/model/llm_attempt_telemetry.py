"""Record timing and usage for main-loop streaming attempts."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from tars.agentic.context.context_telemetry import (
    update_context_inspector_attempt,
    update_context_inspector_usage,
)
from tars.agentic.usage.usage_call_ledger import link_inspector_call
from tars.llm_request_capture import request_capture


def attribute_stream_usage(
    state: dict[str, Any], usage_call: dict[str, Any] | None, *, iteration: int, attempt: int,
) -> None:
    if usage_call is None:
        return
    total_in = usage_call["input_tokens"]
    cached = usage_call["cached_input_tokens"]
    update_context_inspector_usage(
        state,
        turn_id=usage_call["turn_id"],
        iteration=iteration,
        attempt=attempt,
        model=usage_call["model"],
        input_tokens=total_in,
        cached_input_tokens=cached,
        cache_hit_pct=100 * cached // total_in if total_in else 0,
        output_tokens=usage_call["output_tokens"],
        recorded_at=usage_call["recorded_at"],
    )
    link_inspector_call(state, usage_call, iteration, attempt)


def consume_with_attempt_telemetry(
    state: dict[str, Any], *, iteration: int, attempt: int,
    consume: Callable[..., Any], kwargs: dict[str, Any],
    emit: Callable[[dict[str, Any]], None], timeout: float,
) -> Any:
    started = time.monotonic()
    first_event: float | None = None

    def observed_emit(event: dict[str, Any]) -> None:
        nonlocal first_event
        if first_event is None:
            first_event = time.monotonic() - started
        emit(event)

    error: BaseException | None = None
    try:
        return consume({
            **kwargs,
            "request_capture": request_capture(
                state, "agent", iteration=iteration, attempt=attempt,
            ),
        }, observed_emit, timeout)
    except Exception as exc:
        error = exc
        raise
    finally:
        update_context_inspector_attempt(
            state, turn_id=state.get("_current_turn_id"),
            iteration=iteration, attempt=attempt,
            duration_seconds=time.monotonic() - started,
            first_event_seconds=first_event, error=error,
        )
