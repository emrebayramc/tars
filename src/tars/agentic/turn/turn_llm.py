from __future__ import annotations

# ruff: noqa: E501
import logging
import time
from collections.abc import Callable
from typing import Any

from tars import model_provider
from tars.agentic.context.chain_instructions import (
    instructions_in_input,
    place_instructions,
    record_instruction_payload,
    stream_request_kwargs,
)
from tars.agentic.context.chain_replay import _bounded_auto_disabled_replay
from tars.agentic.context.context_pressure import _model_max_output_tokens
from tars.agentic.context.context_telemetry import (
    append_context_inspector_record,
    append_prompt_snapshot,
    log_and_span_context_breakdown,
)
from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.context.prompt_cache_telemetry import cache_prefix_telemetry
from tars.agentic.context.response_chain_tracking import record_submitted_input
from tars.agentic.context.response_chaining import (
    ChainResetReason,
    disable_response_chaining_for_session,
    reset_response_chain_candidate,
)
from tars.agentic.evidence.action_log import _STREAM_TIMEOUT_REPLAY_BUDGETS
from tars.agentic.evidence.evidence_packet import revision_replay_metrics
from tars.agentic.model.cancellable_provider import (
    consume_turn_stream as _consume_stream,
)
from tars.agentic.model.cancellable_provider import (
    provider_turn_context,
)
from tars.agentic.model.llm_attempt_telemetry import attribute_stream_usage, consume_with_attempt_telemetry
from tars.agentic.model.llm_retry import (
    TurnModelCancelledError,
    is_retryable_provider_api_error,
    wait_for_turn_retry,
)
from tars.agentic.model.llm_runtime import (
    _LLM_STREAM_RETRY_EXCEPTIONS,
    _is_llm_stream_failure,
    _is_rate_limit_exception,
    _max_stream_timeouts_per_turn,
    _responses_reasoning_payload,
    _short_exception_for_user,
    _timeout,
)
from tars.agentic.model.request_admission import request_breakdown
from tars.agentic.model.token_reservation import (
    record_request_envelope,
    record_token_density,
    request_envelope,
)
from tars.agentic.primary.primary_request_input import prepare_primary_request
from tars.agentic.terminal.terminal_transport import (
    TERMINAL_TOOL_INSTRUCTIONS,
    terminal_request_kwargs,
    uses_terminal_tool,
)
from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated
from tars.agentic.tools.tool_runtime import (
    _is_previous_response_not_found,
    _is_responses_tool_call_id_mismatch,
)
from tars.agentic.turn.turn_model_configuration import model_connection_for_iteration
from tars.agentic.turn.turn_response_format import response_format_for_iteration
from tars.agentic.turn.turn_state import (
    _apply_replay_pressure_budget_if_needed,
    _clear_stream_timeout_replay_budget_after_success,
    _try_non_stream_recovery_call,
)
from tars.agentic.usage._usage import record_usage
from tars.llm_utils import sampling_kwargs_for_model
from tars.runtime_context import turn_scratch
from tars.telemetry import get_tracer
from tars.turn_steering import STEERING_PENDING

_log = logging.getLogger("tars.agentic")
_OUTPUT_LIMIT_MESSAGE = "ERROR: The model reached its output token limit. No partial tool calls were executed."


def _record_policy_block(
    state: dict[str, Any], error: model_provider.ContentPolicyViolationError,
) -> None:
    _log.warning(
        "Model provider content filter blocked the turn (provider=%s, code=%s)",
        error.llm_provider, error.code,
    )
    state["assistant_text"] = (
        "ERROR: The model provider's content filter blocked this turn. "
        "TARS did not retry after the block."
    )


def _call_llm_with_retries(
    state: dict[str, Any],
    *,
    iteration: int,
    model: str,
    effort: str,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools_for_turn: list[dict[str, Any]] | None,
    user_text: str,
    sid: str,
    chain_mode: Any,
    route_context_chars: int,
    emit: Callable[[dict[str, Any]], None],
    instruction_segments: list[tuple[str, str]] | None = None,
    commentary_only: bool = False,
    expected_steering_ids: tuple[str, ...] | None = None,
    turn_ref: object | None = None,
    request_tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
) -> Any | None:
    """Call the Responses API for one agent-loop iteration with existing retry semantics.

    ``request_tools`` and ``tool_choice`` send the turn's unchanged schema with
    the narrowing in tool_choice (see cache_preserving_tools); calls are still
    validated against ``tools_for_turn`` by the caller.
    """
    turn_ref = state.get("_turn_token") if turn_ref is None else turn_ref
    if _turn_was_invalidated(state, turn_ref):
        return None
    connection = model_connection_for_iteration(state, model, effort, iteration)
    terminal_kwargs = {
        "instructions": instructions, "tools": [],
        "text": {"format": {"type": "text"}},
    } if commentary_only else terminal_request_kwargs(
        model, text_format=response_format_for_iteration(state, effort, iteration),
        tools=tools_for_turn if tool_choice is None else request_tools, instructions=instructions,
    )
    if tool_choice is not None and not commentary_only:
        terminal_kwargs["tool_choice"] = tool_choice
    instructions, tools_for_turn = terminal_kwargs["instructions"], terminal_kwargs["tools"]
    if not commentary_only and uses_terminal_tool(model) and instruction_segments is not None:
        instruction_segments = [
            *instruction_segments, ("terminal_transport", "\n\n" + TERMINAL_TOOL_INSTRUCTIONS),
        ]
    resp_kwargs: dict[str, Any] = {
        "model": model,
        "input": input_items,
        "max_output_tokens": _model_max_output_tokens(model),
        "reasoning": _responses_reasoning_payload(model, effort),
        **terminal_kwargs,
        "force_timeout": _timeout(),
        "drop_params": True,
        **connection,
    }

    if not model.startswith("azure/"):
        resp_kwargs["prompt_cache_retention"] = "24h"

    if effort == "none":
        resp_kwargs.update(sampling_kwargs_for_model(model, temperature=0.0))

    with get_tracer().start_as_current_span("tars.agentic.responses") as span:
        span.set_attribute("iteration", iteration)
        span.set_attribute("reasoning_effort", effort)
        span.set_attribute("agentic.context.route_context_chars", route_context_chars)
        hard_timeout = _timeout() + 30

        input_snapshot = list(input_items)
        used_non_stream_recovery = False

        for _attempt in range(4):
            if _turn_was_invalidated(state, turn_ref):
                return None
            prepared = prepare_primary_request(
                state, model=model, requested_output=_model_max_output_tokens(model),
                instructions=instructions, input_snapshot=input_snapshot, tools=tools_for_turn,
                response_format=resp_kwargs.get("text"), user_text=user_text,
                original_input=input_items, iteration=iteration, attempt=_attempt + 1,
                chain_mode=chain_mode,
                expected_steering_ids=expected_steering_ids,
            )
            if prepared is STEERING_PENDING:
                return prepared
            admitted, previous_response_id, chain_event = prepared
            input_snapshot = admitted.input_snapshot
            rk: dict[str, Any] = {**resp_kwargs, "input": input_snapshot}
            if previous_response_id:
                rk["previous_response_id"] = previous_response_id
            prepared_input = admitted.prepared_input
            request_chained = bool(rk.get("previous_response_id"))
            request_input = prepared_input.items
            request_instructions, request_segments = instructions, instruction_segments
            send_input, instructions_sent_in_input = request_input, False
            if instructions_in_input(model):
                send_input, instructions_sent_in_input = place_instructions(
                    state, instructions=request_instructions, segments=request_segments,
                    input_items=request_input, previous_response_id=rk.get("previous_response_id"),
                )
            stream_kwargs = stream_request_kwargs(
                rk, input_items=send_input, instructions=request_instructions,
                instructions_in_input=instructions_sent_in_input,
            )

            bd = log_and_span_context_breakdown(
                session_id=str(sid),
                iteration=iteration,
                attempt=_attempt + 1,
                instructions=request_instructions,
                input_items=request_input,
                span=span,
                tools=tools_for_turn,
            )
            stream_kwargs["max_output_tokens"] = admitted.max_output_tokens
            resp_kwargs["max_output_tokens"] = stream_kwargs["max_output_tokens"]
            cache_prefix = cache_prefix_telemetry(
                state,
                model=model,
                instructions=request_instructions,
                input_items=request_input,
                tools=tools_for_turn,
                instruction_segments=request_segments,
            )
            append_context_inspector_record(
                state,
                turn_id=state.get("_current_turn_id"),
                iteration=iteration,
                attempt=_attempt + 1,
                breakdown=bd,
                chain=chain_event,
                replay_metrics=revision_replay_metrics(state),
            )
            append_prompt_snapshot(
                state,
                turn_id=state.get("_current_turn_id"),
                iteration=iteration,
                attempt=_attempt + 1,
                model=model,
                effort=effort,
                instructions=request_instructions,
                input_items=request_input,
                tools=tools_for_turn,
                breakdown=bd,
                previous_response_id=rk.get("previous_response_id"),
                chain=chain_event,
                cache_prefix=cache_prefix,
            )
            _log.info(
                "calling LLM iter=%d attempt=%d timeout=%ds input_items=%d",
                iteration, _attempt + 1, hard_timeout, len(rk["input"]),
            )
            _llm_call_start = time.monotonic()
            try:
                context_token = provider_turn_context.set((state, turn_ref))
                try:
                    prepared_input.record_attempt(state)
                    resp = consume_with_attempt_telemetry(
                        state, iteration=iteration, attempt=_attempt + 1,
                        consume=_consume_stream, kwargs=stream_kwargs,
                        emit=lambda event: emit(event) if not _turn_was_invalidated(state, turn_ref) else None,
                        timeout=hard_timeout,
                    )
                finally:
                    provider_turn_context.reset(context_token)
                break
            except TurnModelCancelledError:
                return None
            except (_LLM_STREAM_RETRY_EXCEPTIONS + (model_provider.ResponseOutputLimitError,)) as exc:
                if _turn_was_invalidated(state, turn_ref):
                    return None
                _log.error("LLM call failed after %.0fs (attempt %d/4): %s: %s",
                           time.monotonic() - _llm_call_start, _attempt + 1,
                           type(exc).__name__, exc)
                output_limit = isinstance(exc, model_provider.ResponseOutputLimitError)
                if output_limit:
                    usage_call = record_usage(state, model=model, usage=exc.usage)
                    attribute_stream_usage(state, usage_call, iteration=iteration, attempt=_attempt + 1)
                elif _is_llm_stream_failure(exc):
                    state["_last_stream_failure_error"] = _short_exception_for_user(exc)
                    reset_response_chain_candidate(
                        state,
                        reason=ChainResetReason.STREAM_TIMEOUT,
                        mode=chain_mode,
                    )
                    state["_turn_stream_timeouts"] = int(state.get("_turn_stream_timeouts") or 0) + 1
                    if int(state.get("_turn_stream_timeouts") or 0) >= 2:
                        disable_response_chaining_for_session(
                            state,
                            reason=ChainResetReason.STREAM_TIMEOUT,
                            mode=chain_mode,
                            failure_detail=(
                                f"{type(exc).__name__}: {_short_exception_for_user(exc)}"
                            ),
                            iteration=iteration,
                        )
                    timeout_index = min(
                        int(state.get("_turn_stream_timeouts") or 1) - 1,
                        len(_STREAM_TIMEOUT_REPLAY_BUDGETS) - 1,
                    )
                    state["_stream_timeout_replay_budget"] = _STREAM_TIMEOUT_REPLAY_BUDGETS[timeout_index]
                turn_timeouts = int(state.get("_turn_stream_timeouts") or 0)
                if output_limit or turn_timeouts >= _max_stream_timeouts_per_turn():
                    if not output_limit:
                        _log.error("turn stream-timeout budget exhausted (%d)", turn_timeouts)
                    if _is_rate_limit_exception(exc) and not wait_for_turn_retry(
                        state, turn_ref, 15 * (2 ** min(_attempt, 2))
                    ):
                        return None
                    try:
                        recovery_resp = _try_non_stream_recovery_call(
                            state,
                            resp_kwargs=resp_kwargs,
                            instructions=instructions,
                            user_text=user_text,
                            hard_timeout=hard_timeout,
                            turn_ref=turn_ref,
                            expected_steering_ids=expected_steering_ids,
                        )
                    except model_provider.exceptions.ContentPolicyViolationError as policy_error:
                        if not _turn_was_invalidated(state, turn_ref):
                            _record_policy_block(state, policy_error)
                        return None
                    except model_provider.ResponseOutputLimitError as limit_error:
                        if not _turn_was_invalidated(state, turn_ref):
                            record_usage(state, model=model, usage=limit_error.usage)
                            state["assistant_text"] = _OUTPUT_LIMIT_MESSAGE
                        return None
                    if _turn_was_invalidated(state, turn_ref):
                        return None
                    if recovery_resp is STEERING_PENDING:
                        return recovery_resp
                    if recovery_resp is not None:
                        request_instructions = instructions
                        request_segments = instruction_segments
                        resp, prepared_input = recovery_resp
                        request_chained = False
                        instructions_sent_in_input = False
                        used_non_stream_recovery = True
                        break
                    recovery_detail = str(
                        state.get("_last_non_stream_recovery_error")
                        or "unknown recovery error"
                    )
                    if output_limit:
                        state["assistant_text"] = (
                            f"{_OUTPUT_LIMIT_MESSAGE} Non-stream recovery failed ({recovery_detail})."
                        )
                        return None
                    state["_consecutive_turn_timeouts"] = (
                        int(state.get("_consecutive_turn_timeouts") or 0) + 1
                    )
                    stream_detail = str(
                        state.get("_last_stream_failure_error")
                        or f"{type(exc).__name__}: {exc}"
                    )
                    state["_terminal_failure"] = {
                        "turn_uid": state.get("_current_turn_uid"), "turn_token": state.get("_turn_token"),
                        "stage": "llm_stream", "kind": "stream_failed",
                    }
                    state["assistant_text"] = (
                        f"ERROR: LLM stream failed {turn_timeouts} times ({stream_detail}). "
                        f"Non-stream recovery failed ({recovery_detail}). "
                        "Reply 'continue' to resume with saved tool context, or retry with a smaller request."
                    )
                    return None
                if _attempt == 3:
                    state["assistant_text"] = (
                        f"ERROR: LLM API failed on 4 consecutive attempts "
                        f"({_short_exception_for_user(exc)}). Try again."
                    )
                    return None
                if _is_rate_limit_exception(exc):
                    sleep_sec = 15 * (2 ** _attempt)
                    _log.info("rate-limited stream failure backoff: sleeping %ds", sleep_sec)
                    if not wait_for_turn_retry(state, turn_ref, sleep_sec):
                        return None
                input_snapshot = _build_iteration_input(state, user_text)
                turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                input_snapshot = _apply_replay_pressure_budget_if_needed(
                    state,
                    instructions=instructions,
                    input_items=input_snapshot,
                    user_text=user_text,
                )
            except model_provider.exceptions.BadRequestError as exc:
                if _is_rate_limit_exception(exc):
                    if _attempt == 3:
                        state["assistant_text"] = (
                            "ERROR: LLM capacity limit after 4 attempts. Try again later."
                        )
                        return None
                    if not wait_for_turn_retry(state, turn_ref, 15 * (2 ** _attempt)):
                        return None
                    input_snapshot = _build_iteration_input(state, user_text)
                    turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                    input_snapshot = _apply_replay_pressure_budget_if_needed(
                        state, instructions=instructions, input_items=input_snapshot,
                        user_text=user_text,
                    )
                    continue
                if _is_previous_response_not_found(exc) or _is_responses_tool_call_id_mismatch(exc):
                    reset_reason = (
                        ChainResetReason.PREVIOUS_RESPONSE_NOT_FOUND
                        if _is_previous_response_not_found(exc)
                        else ChainResetReason.TOOL_CALL_ID_MISMATCH
                    )
                    disable_response_chaining_for_session(
                        state,
                        reason=reset_reason,
                        mode=chain_mode,
                        failure_detail=(
                            f"{type(exc).__name__}: {_short_exception_for_user(exc)}"
                        ),
                        iteration=iteration,
                    )
                    _log.warning(
                        "LLM response chain continuity failed (%s, attempt %d/4) — refreshing input from local replay: %s",
                        reset_reason.value,
                        _attempt + 1,
                        exc,
                    )
                    if _attempt == 3:
                        state["assistant_text"] = (
                            f"ERROR: LLM API response chain reset failed after 4 retries "
                            f"({reset_reason.value}). Try again."
                        )
                        return None
                    if not wait_for_turn_retry(state, turn_ref, 1 + _attempt):
                        return None
                    input_snapshot = _build_iteration_input(state, user_text)
                    turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                    input_snapshot = _bounded_auto_disabled_replay(
                        state,
                        instructions=instructions,
                        input_items=input_snapshot,
                        user_text=user_text,
                    )
                    continue
                raise
            except model_provider.exceptions.RateLimitError as exc:
                _log.warning("LLM rate limit (attempt %d/4): %s", _attempt + 1, exc)
                if _attempt == 3:
                    state["assistant_text"] = (
                        f"ERROR: {model} request failed after 4 attempts.\n\n"
                        f"Provider error: {_short_exception_for_user(exc)}"
                    )
                    return None
                sleep_sec = 15 * (2 ** _attempt)
                _log.info("rate limit backoff: sleeping %ds", sleep_sec)
                if not wait_for_turn_retry(state, turn_ref, sleep_sec):
                    return None
                input_snapshot = _build_iteration_input(state, user_text)
                turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                input_snapshot = _apply_replay_pressure_budget_if_needed(
                    state,
                    instructions=instructions,
                    input_items=input_snapshot,
                    user_text=user_text,
                )
            except model_provider.exceptions.ContentPolicyViolationError as exc:
                if not _turn_was_invalidated(state, turn_ref):
                    _record_policy_block(state, exc)
                return None
            except model_provider.exceptions.APIError as exc:
                if (request_chained and model.startswith("qwencloud/")
                        and exc.status_code == 404):
                    disable_response_chaining_for_session(
                        state, reason=ChainResetReason.PREVIOUS_RESPONSE_NOT_FOUND,
                        mode=chain_mode, failure_detail=_short_exception_for_user(exc),
                        iteration=iteration,
                    )
                    if _attempt == 3:
                        state["assistant_text"] = (
                            "ERROR: Qwen response continuation failed after 4 attempts."
                        )
                        return None
                    if not wait_for_turn_retry(state, turn_ref, 1 + _attempt):
                        return None
                    turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                    input_snapshot = _bounded_auto_disabled_replay(
                        state, instructions=instructions,
                        input_items=_build_iteration_input(state, user_text),
                        user_text=user_text,
                    )
                    continue
                if not is_retryable_provider_api_error(exc):
                    raise
                reset_response_chain_candidate(
                    state,
                    reason=ChainResetReason.PROVIDER_RETRY,
                    mode=chain_mode,
                )
                _log.warning("LLM API error (attempt %d/4): %s: %s", _attempt + 1, type(exc).__name__, exc)
                if _attempt == 3:
                    state["assistant_text"] = (
                        f"ERROR: LLM API failed after 4 attempts: "
                        f"{_short_exception_for_user(exc)}. Try again."
                    )
                    return None
                delay = 15 * (2 ** _attempt) if _is_rate_limit_exception(exc) else 2 ** _attempt
                if not wait_for_turn_retry(state, turn_ref, delay):
                    return None
                input_snapshot = _build_iteration_input(state, user_text)
                turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                input_snapshot = _apply_replay_pressure_budget_if_needed(
                    state,
                    instructions=instructions,
                    input_items=input_snapshot,
                    user_text=user_text,
                )
            except (
                model_provider.exceptions.InternalServerError,
                model_provider.exceptions.APIConnectionError,
                model_provider.exceptions.ServiceUnavailableError,
                ConnectionError,
                OSError,
            ) as exc:
                reset_response_chain_candidate(
                    state,
                    reason=ChainResetReason.PROVIDER_RETRY,
                    mode=chain_mode,
                )
                _log.warning("LLM API error (attempt %d/4): %s: %s", _attempt + 1, type(exc).__name__, exc)
                if _attempt == 3:
                    state["assistant_text"] = (
                        f"ERROR: LLM API failed after 4 attempts: "
                        f"{_short_exception_for_user(exc)}. Try again."
                    )
                    return None
                if not wait_for_turn_retry(state, turn_ref, 2 ** _attempt):
                    return None
                input_snapshot = _build_iteration_input(state, user_text)
                turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
                input_snapshot = _apply_replay_pressure_budget_if_needed(
                    state,
                    instructions=instructions,
                    input_items=input_snapshot,
                    user_text=user_text,
                )
        else:
            _log.error("LLM retry loop exhausted without success at iteration %d", iteration)
            state["assistant_text"] = "ERROR: LLM API failed after 4 retry attempts. Try again."
            return None

        if _turn_was_invalidated(state, turn_ref):
            return None
        _clear_stream_timeout_replay_budget_after_success(state)
        record_submitted_input(state, prepared_input, acknowledge_steering=not commentary_only)
        record_instruction_payload(
            state, response_id=resp.id, instructions=request_instructions,
            segments=request_segments, instructions_in_input=instructions_sent_in_input,
        )
        record_request_envelope(
            state, response_id=resp.id,
            envelope=request_envelope(request_instructions, tools_for_turn, resp_kwargs.get("text")),
        )

        usage_call = record_usage(state, model=model, usage=getattr(resp, "usage", None))
        if not used_non_stream_recovery:
            attribute_stream_usage(state, usage_call, iteration=iteration, attempt=_attempt + 1)
        usage = usage_call or {}
        total_in = usage.get("input_tokens", 0)
        cached = usage.get("cached_input_tokens", 0)
        cache_pct = 100 * cached // total_in if total_in else 0
        output_tokens = usage.get("output_tokens", 0)
        admitted_breakdown = request_breakdown(
            request_instructions, prepared_input.items, tools_for_turn, resp_kwargs.get("text"),
        )
        record_token_density(
            state, model=model, prompt_chars=admitted_breakdown["total_chars"],
            input_tokens=total_in, chained=request_chained,
            image_blocks=admitted_breakdown["input_image_blocks"],
        )
        span.set_attribute("agentic.llm.input_tokens", total_in)
        span.set_attribute("agentic.llm.cached_input_tokens", cached)
        span.set_attribute("agentic.llm.cache_hit_pct", cache_pct)
        span.set_attribute("agentic.llm.output_tokens", output_tokens)
        _log.info(
            "agentic response: id=%s, items=%d, tokens=%d, cached=%d (%d%%), out=%d, elapsed=%.1fs",
            resp.id, len(resp.output), total_in, cached, cache_pct, output_tokens,
            time.monotonic() - _llm_call_start,
        )
        turn_scratch(state).pop("_provider_context_handoff", None)
        emit({"type": "progress", "text": f"⚡ {total_in:,} in / {output_tokens:,} out • cache {cache_pct}%"})
        return resp
