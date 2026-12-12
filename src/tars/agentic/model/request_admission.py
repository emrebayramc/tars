"""Admit the complete model input before consuming a provider attempt."""
from __future__ import annotations

import json
from dataclasses import dataclass
from math import ceil, floor
from typing import Any

from tars.agentic.context.context_telemetry import breakdown_agentic_input
from tars.agentic.context.response_chain_input import PreparedInput, with_runtime_context
from tars.agentic.context.response_chaining import (
    ChainResetReason,
    _response_chain_context_window_tokens,
    _response_chain_pressure_fraction,
    reset_response_chain_candidate,
)
from tars.agentic.model.token_reservation import request_budget, request_envelope
from tars.runtime_context import turn_scratch


def request_breakdown(instructions, items, tools, response_format=None):
    breakdown = breakdown_agentic_input(instructions, items, tools)
    if response_format:
        breakdown["total_chars"] += len(json.dumps(response_format, ensure_ascii=False))
    return breakdown


def pressure_handoff_replay_limit(model, requested_output, state):
    from tars.agentic.context.replay_evidence import requested_evidence_context

    budget = request_budget(model, requested_output, 0, state=state)
    density = budget.tokens_per_char
    for record in reversed(state.get("_context_inspector") or []):
        if (isinstance(record, dict) and record.get("model") == model
                and record.get("turn_id") == state.get("_current_turn_id")
                and (record.get("chain") or {}).get("chained") is False
                and record.get("total_chars") and record.get("actual_input_tokens")):
            density = max(density, record["actual_input_tokens"] / record["total_chars"])
            break

    chain = state.get("_turn_function_chain") or []
    latest = (
        chain[-1]
        if chain and chain[-1].get("turn_id") == state.get("_current_turn_id")
        else {}
    )
    batch_chars = sum(
        len(str(entry.get("arguments_json") or "")) + len(str(entry.get("output") or ""))
        for entry in chain
        if latest and (entry.get("turn_id"), entry.get("iteration")) == (
            latest.get("turn_id"), latest.get("iteration"),
        )
    )
    # Instructions and tool schemas are request-level fields, not appended
    # conversation items. Reserve room for future results, not extra copies.
    continuation_chars = batch_chars + len(requested_evidence_context(state))
    threshold = max(1, int(
        _response_chain_context_window_tokens(model) * _response_chain_pressure_fraction()
    ))
    # Use the latest batch as a size proxy for two future continuation steps.
    return min(
        budget.input_character_limit,
        max(0, floor(
            (threshold - 2 * ceil(continuation_chars * density)) / density
        )),
    )


@dataclass(frozen=True)
class AdmittedRequest:
    input_snapshot: list[dict[str, Any]]
    prepared_input: PreparedInput
    max_output_tokens: int
    rebuilt: bool


def admit_primary_request(
    state, *, model, requested_output, instructions, input_snapshot, tools, response_format,
    user_text, chained, handoff=False, chain_mode=None,
) -> AdmittedRequest:
    """Rebuild oversized provider history locally; never trim the current user request."""
    from tars.agentic.context.iteration_input import _build_iteration_input
    from tars.agentic.turn.turn_compaction import _maybe_update_turn_compaction
    from tars.agentic.turn.turn_state import _apply_replay_pressure_budget_if_needed

    prepared = with_runtime_context(state, input_snapshot, chained=chained, handoff=handoff)
    if handoff:
        base_chars = breakdown_agentic_input(instructions, input_snapshot, tools)["total_chars"]
        prepared_chars = request_breakdown(
            instructions, prepared.items, tools, response_format,
        )["total_chars"]
        appended_chars = max(0, prepared_chars - base_chars)
        rebuilt_input = _apply_replay_pressure_budget_if_needed(
            state, instructions=instructions, input_items=input_snapshot, user_text=user_text,
            context_limit_chars=max(
                0, pressure_handoff_replay_limit(model, requested_output, state) - appended_chars,
            ),
            tools=tools,
        )
        if rebuilt_input is not input_snapshot:
            input_snapshot = rebuilt_input
            prepared = with_runtime_context(state, input_snapshot, chained=False, handoff=True)
    breakdown = request_breakdown(instructions, prepared.items, tools, response_format)
    budget = request_budget(
        model, requested_output, breakdown["total_chars"], state=state, chained=chained,
        envelope=request_envelope(instructions, tools, response_format),
    )
    rebuilt = budget.needs_compaction
    if rebuilt:
        reset_response_chain_candidate(
            state, reason=ChainResetReason.PROVIDER_CONTEXT_PRESSURE, mode=chain_mode,
        )
        turn_scratch(state)["_response_chaining_next_input"] = "full_replay"
        _maybe_update_turn_compaction(state, force=True)
        input_snapshot = _build_iteration_input(state, user_text)
        prepared = with_runtime_context(state, input_snapshot, chained=False, handoff=True)
        breakdown = request_breakdown(instructions, prepared.items, tools, response_format)
        budget = request_budget(model, requested_output, breakdown["total_chars"], state=state)
        base_chars = breakdown_agentic_input(instructions, input_snapshot, tools)["total_chars"]
        appended_chars = max(0, breakdown["total_chars"] - base_chars)
        input_snapshot = _apply_replay_pressure_budget_if_needed(
            state, instructions=instructions, input_items=input_snapshot, user_text=user_text,
            context_limit_chars=max(
                0, pressure_handoff_replay_limit(model, requested_output, state) - appended_chars,
            ),
            tools=tools,
        )
        prepared = with_runtime_context(state, input_snapshot, chained=False, handoff=True)
        breakdown = request_breakdown(instructions, prepared.items, tools, response_format)
        budget = request_budget(model, requested_output, breakdown["total_chars"], state=state)
    return AdmittedRequest(input_snapshot, prepared, budget.output_tokens(), rebuilt)
