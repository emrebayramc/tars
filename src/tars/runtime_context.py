"""Disposable turn state and live resources, separate from durable session records."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import copy, deepcopy
from dataclasses import dataclass, field
from typing import Any, TypedDict


class TurnScratch(TypedDict, total=False):
    _pending_guidance_writes: dict[str, str]
    _rendered_guidance_version: int
    _request_token_densities: dict[str, float]
    _steering_attempted_ids: list[str]
    _steering_model_ids: list[str]
    _steering_provider_ids: list[str]
    _wait_steering_attempted_ids: list[str]
    _turn_compaction: dict[str, Any]
    _delivery_boundary: dict[str, Any]
    _iteration_feedback: str
    _iteration_objective_projection: tuple[str, ...]
    _objective_projection_in_chain: bool
    _primary_scope_record_in_chain: str | None
    _execution_checkpoint: dict[str, Any]
    _pending_evidence_snapshot: dict[str, Any]
    _provider_context_handoff: dict[str, Any]
    _completion_rejection_used: bool
    _terminal_control_repair_only: bool
    _terminal_proposal_repair: tuple[str, bool]
    _completion_citation_repair: dict[str, Any]
    _published_siblings: dict[str, dict[str, Any]]
    _terminal_repair_was_working: bool
    _goal_stop_repair_evidence: tuple[tuple[str, ...], tuple[str, ...]]
    _completion_rejection_chain_length: int
    _completion_rejection_count: int
    _terminal_response_failure: str
    _terminal_response_blocked: bool
    _terminal_response_source: dict[str, Any]
    _terminal_only_answer: str
    _terminal_answer_evidence: dict[str, str]
    _terminal_outcome: dict[str, Any]
    _edit_recovery_after: int
    _execution_plan_turn_id: int
    _response_chaining_next_input: str
    _agentic_last_tool_batch: list
    _tool_result_context_requested_call_ids: list[str]
    _manage_evidence_results: dict
    _evidence_no_change_streak: int
    _requested_tool_packs: list[str]
    _answer_only_tools_requested: int
    _objective_control_only_turn_uid: str
    _prompt_cache_prefix_by_model: dict
    _inherited_tool_evidence_source_turn_id: int
    _inherited_tool_call_ids: set[str]
    _replay_demoted_call_ids: set[str]
    _full_output_artifact_chars: dict[str, int]
    _full_output_artifact_sha256: dict[str, str]


@dataclass
class TurnResources:
    on_progress: Callable[[str], None] | None = None
    signal_sse: Callable[[], None] | None = None
    sse_loop: asyncio.AbstractEventLoop | None = None
    sse_wake: asyncio.Event | None = None
    qwen_connection: dict[str, str] | None = None
    on_remote_wait: Callable[[dict[str, Any], list[str], object], None] | None = None


@dataclass
class TurnContext:
    owner_id: int
    identity: tuple[object, object]
    scratch: TurnScratch = field(default_factory=dict)
    resources: TurnResources = field(default_factory=TurnResources)


def turn_context(state: dict[str, Any] | None) -> TurnContext:
    if state is None:
        return TurnContext(0, (None, None))
    identity = (state.get("_current_turn_uid"), state.get("_current_turn_id"))
    current = state.get("_turn_context")
    if not isinstance(current, TurnContext) or current.identity != identity:
        current = TurnContext(id(state), identity)
        # Older adapters can still supply flat transient state at their boundary.
        current.scratch.update({
            key: state.pop(key) for key in TurnScratch.__annotations__ if key in state
        })
        state["_turn_context"] = current
    elif current.owner_id != id(state):
        # Classifier/subagent candidates must not mutate their parent's scratch.
        current = TurnContext(
            id(state), identity, deepcopy(current.scratch), copy(current.resources),
        )
        state["_turn_context"] = current
    for name in TurnResources.__dataclass_fields__:
        key = "_" + name
        if key in state:
            setattr(current.resources, name, state.pop(key))
    return current


def turn_scratch(state: dict[str, Any] | None) -> TurnScratch:
    return turn_context(state).scratch


def turn_resources(state: dict[str, Any] | None) -> TurnResources:
    return turn_context(state).resources


def reset_turn_scratch(state: dict[str, Any]) -> None:
    turn_context(state).scratch = {}
