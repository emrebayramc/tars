"""Task-local provider continuity with authoritative transcript replay on rejection."""
from __future__ import annotations

import json
import logging
import time

from tars import model_provider
from tars.agentic.context.response_chaining import (
    ChainResetReason,
    ResponseChainingMode,
    disable_response_chaining_for_session,
    record_chain_call_telemetry,
    record_response_chain_candidate,
    record_response_chain_tool_outputs,
    record_response_chain_use,
    reset_response_chain_candidate,
    response_chain_candidate,
    response_chaining_mode,
)
from tars.agentic.evidence.invocation_output import credential_redacted_output
from tars.agentic.model.request_admission import request_breakdown
from tars.agentic.model.token_reservation import (
    record_request_envelope,
    record_token_density,
    request_budget,
    request_envelope,
)
from tars.agentic.subagents.replay_context import model_context, working_context
from tars.llm_request_capture import request_capture
from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.subagents")


def provider_failure(error, *, model, iteration):
    """A provider failure is an incomplete subtask, not loss of the parent's work."""
    details = {
        "error_type": type(error).__name__,
        "message": credential_redacted_output(str(error).strip())
        or "Provider request did not return a response.",
        "model": model, "iteration": iteration,
    }
    _log.error("Subagent provider failure: %s", details, exc_info=True)
    return details


def child_chain_mode():
    mode = response_chaining_mode()
    return ResponseChainingMode.INTRA_TURN if mode == ResponseChainingMode.CROSS_TURN else mode


def reset_child_continuity(child):
    reset_response_chain_candidate(
        child, reason=ChainResetReason.RESTART_RESUME, mode=child_chain_mode(),
    )


def record_child_response(child, response, iteration, call_ids):
    mode = child_chain_mode()
    usage = getattr(response, "usage", None)
    child["_context_inspector"] = [{
        "turn_id": child.get("_current_turn_id"),
        "actual_input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
    }]
    reset_response_chain_candidate(child, reason=ChainResetReason.EMPTY_RESPONSE, mode=mode)
    record_response_chain_candidate(
        child, response_id=getattr(response, "id", None),
        turn_id=child.get("_current_turn_id"), iteration=iteration,
        model=child["_subagent_model"], tool_call_ids=call_ids,
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0), mode=mode,
    )


def record_child_outputs(child, call_ids):
    record_response_chain_tool_outputs(child, tool_call_ids=call_ids, mode=child_chain_mode())


def call_child_model(
    *, child, parent, model, transcript, summary, iteration, continuation, context,
    instructions, tools, label, deadline, per_llm_timeout, task_id, turn_id, origin,
):
    from tars.agentic.model.cancellable_provider import run_cancellable_provider
    from tars.agentic.objective.objective_result_fence import require_origin
    from tars.agentic.tools.tool_runtime import (
        _is_previous_response_not_found,
        _is_responses_tool_call_id_mismatch,
    )
    from tars.agentic.usage._usage import record_usage
    from tars.llm_utils import is_reasoning_model
    from tars.server.remote_tool_inbox import RemoteToolWaitCancelledError, require_remote_tool_dispatch

    child["_subagent_model"] = model
    mode = child_chain_mode()
    info = child.get("_response_chaining") or {}
    required = set(info.get("required_tool_call_ids") or [])
    outputs = [
        {key: item[key] for key in ("type", "call_id", "output")} for item in transcript
        if item.get("type") == "function_call_output" and item.get("call_id") in required
    ]
    tail = working_context(child, summary, iteration - 1, continuation, transcript)
    previous, reason = response_chain_candidate(
        child, current_turn_id=child.get("_current_turn_id"), current_model=model, mode=mode,
        additional_input_chars=len(json.dumps([*outputs, tail], ensure_ascii=False)) + len(context),
    )
    if previous and {item["call_id"] for item in outputs} != required:
        previous, reason = None, ChainResetReason.PENDING_REMOTE_TOOL_BATCH
    connection = model_provider.connection_for(model, turn_resources(child).qwen_connection)
    envelope = request_envelope(instructions, tools)
    for attempt in (1, 2):
        cancellation = child.get("_local_process_cancellation")
        if cancellation is not None and cancellation.is_set():
            raise RemoteToolWaitCancelledError("Subagent was cancelled")
        require_remote_tool_dispatch(child)
        require_origin(child, origin)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Subagent deadline elapsed before model request")
        items = [*outputs, tail] if previous else model_context(
            transcript, child, summary, iteration - 1, continuation,
        )
        if context:
            items.append({"role": "developer", "content": context})
        breakdown = request_breakdown(instructions, items, tools)
        budget = request_budget(
            model, 8192, breakdown["total_chars"], state=child,
            chained=bool(previous), envelope=envelope,
        )
        if previous and budget.needs_compaction:
            previous, reason = None, ChainResetReason.PROVIDER_CONTEXT_PRESSURE
            reset_response_chain_candidate(child, reason=reason, mode=mode)
            items = model_context(transcript, child, summary, iteration - 1, continuation)
            if context:
                items.append({"role": "developer", "content": context})
            breakdown = request_breakdown(instructions, items, tools)
            budget = request_budget(model, 8192, breakdown["total_chars"], state=child)
        timeout = min(per_llm_timeout, remaining)
        kwargs = {
            "model": model, "input": items, "instructions": instructions, "tools": tools,
            "max_output_tokens": budget.output_tokens(), "force_timeout": timeout,
            "drop_params": True, **connection,
        }
        if previous:
            kwargs["previous_response_id"] = previous
        if is_reasoning_model(model):
            kwargs["reasoning"] = {"effort": "low"}
        if not model.startswith("azure/"):
            kwargs["prompt_cache_retention"] = "24h"
        record_chain_call_telemetry(
            child, turn_id=turn_id, iteration=iteration, attempt=attempt,
            chained=bool(previous), next_input="tool_outputs" if previous else "full_replay",
            skip_reason=reason, previous_response_id=previous,
        )
        try:
            response = run_cancellable_provider(
                {**kwargs, "request_capture": request_capture(
                    child, "subagent", iteration=iteration, attempt=attempt, agent=label,
                )}, child, child.get("_turn_token"), timeout, stream=False,
                cancellation_event=cancellation,
            )
        except model_provider.exceptions.BadRequestError as error:
            if not previous or attempt != 1 or not (
                _is_previous_response_not_found(error) or _is_responses_tool_call_id_mismatch(error)
            ):
                raise
            reason = (
                ChainResetReason.PREVIOUS_RESPONSE_NOT_FOUND
                if _is_previous_response_not_found(error) else ChainResetReason.TOOL_CALL_ID_MISMATCH
            )
            disable_response_chaining_for_session(
                child, reason=reason, mode=mode, failure_detail=str(error), iteration=iteration,
            )
            _log.warning("Subagent %s continuity rejected (%s): %s", task_id, reason, error)
            previous = None
            continue
        except model_provider.exceptions.APIError as error:
            if not (previous and attempt == 1 and model.startswith("qwencloud/")
                    and error.status_code == 404):
                raise
            disable_response_chaining_for_session(
                child, reason=ChainResetReason.PREVIOUS_RESPONSE_NOT_FOUND,
                mode=mode, failure_detail=str(error), iteration=iteration,
            )
            _log.warning("Subagent %s Qwen continuation rejected: %s", task_id, error)
            previous = None
            continue
        if previous:
            record_response_chain_use(child, response_id=previous, iteration=iteration, mode=mode)
        record_token_density(
            child, model=model, prompt_chars=breakdown["total_chars"],
            input_tokens=int(getattr(getattr(response, "usage", None), "input_tokens", 0) or 0),
            chained=bool(previous), image_blocks=breakdown["input_image_blocks"],
        )
        record_request_envelope(
            child, response_id=getattr(response, "id", None), envelope=envelope,
        )
        if parent is not None:
            if task_id:
                from tars.agentic.usage.usage_call_ledger import subagent_usage_call

                with subagent_usage_call(
                    task_id=task_id, turn_id=turn_id, subagent_type=label,
                    child_iteration=iteration, call_purpose="execution", attempt=attempt,
                ):
                    record_usage(parent, model=model, usage=getattr(response, "usage", None))
            else:
                record_usage(parent, model=model, usage=getattr(response, "usage", None))
        return response
    raise RuntimeError("Subagent continuity recovery ended without a response")
