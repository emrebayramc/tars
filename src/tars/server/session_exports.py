from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any

from tars.agentic.objective.objective_compatibility import compatibility_snapshot

_log = logging.getLogger(__name__)


_EXPORT_RUNTIME_KEYS = frozenset(
    {
        "_tool_result_queue",
        "_tool_result_broker",
        "_tool_calls_pending",
        "_tool_result_inbox",
        "_tool_outbox_turn_id",
        "_tool_outbox_dispatched_at",
        "_started_local_calls",
        "_signal_sse",
        "_sse_loop",
        "_sse_wake",
        "_on_progress",
        "_session_checkpoint",
        "_session_journal",
        "_summary_thread",
        "_turn_function_chain",
    }
)

_EXPORT_PAYLOAD_STATE_KEYS = frozenset(
    {
        "session_id",
        "title",
        "created_at",
        "updated_at",
        "working_dir",
        "repository_id",
        "main_objective",
        "current_objective",
        "_canonical_state_revision",
        "_canonical_constraints",
        "_canonical_correction_transition",
        "history",
        "turns",
        "pending_tool",
        "_conversation_transition",
        "_execution_budget",
        "_modularity_guard_decisions",
        "_turn_evidence_rounds",
        "_turn_evidence_rounds_by_turn",
        "_tool_evidence_by_turn",
        "_external_invocation_evidence_by_source_call",
        "_shell_execution_by_source_call",
        "_tool_touched_paths",
        "_file_read_counts",
        "_file_changes",
        "_pending_batch",
        "_pending_messages",
        "_objective_compatibility",
        "_objective_revision",
        "_task_list",
        "_usage",
        "_usage_calls",
        "_agent_usage",
        "_classifier_usage",
        "_usage_pr_checkpoint",
        "_context_inspector",
        "_context_inspector_by_turn",
        "_tool_pack_hydration_by_turn",
        "_skills_runtime",
        "_active_model_runtime",
        "_response_chaining",
        "_pr_review_execution",
        "_last_pr_checkout",
        "_remote_tool_execution_by_turn",
        "_restart_resume_recovery",
        "_turn_chain_telemetry",
        "_turn_chain_telemetry_by_turn",
        "_prompt_snapshots",
        "_prompt_snapshots_by_turn",
        "_current_turn_id",
        "_background_task_ids",
        "_background_task_receipts",
        "_task_workspace_receipts",
        "_background_delivery_scope",
        "_accepted_background_receipts",
        "_background_exploration_evidence",
        "_session_inbox",
    }
)


def _copy_export_value(value: Any) -> Any:
    try:
        return deepcopy(value)
    except TypeError:
        return value


def _turn_identity(turn: Any) -> Any:
    if not isinstance(turn, dict):
        return None
    return turn.get("turn_id", turn.get("id"))


def _turn_ids_from_tail(turns: Any, tail_turns: int | None) -> set[str]:
    if not isinstance(tail_turns, int) or tail_turns <= 0 or not isinstance(turns, list):
        return set()
    return {
        str(turn_id)
        for turn in turns[-tail_turns:]
        for turn_id in [_turn_identity(turn)]
        if turn_id is not None
    }


def _turn_id_for_uid(turns: Any, turn_uid: str | None) -> str | None:
    if not turn_uid or not isinstance(turns, list):
        return None
    for turn in turns:
        if isinstance(turn, dict) and turn.get("turn_uid") == turn_uid:
            turn_id = _turn_identity(turn)
            return str(turn_id) if turn_id is not None else None
    return None


def _export_source_values(state: dict[str, Any], *, include_prompts: bool) -> dict[str, Any]:
    values = {
        key: value
        for key, value in state.items()
        if key in _EXPORT_PAYLOAD_STATE_KEYS
        and key not in _EXPORT_RUNTIME_KEYS
        and (include_prompts or key not in {"_prompt_snapshots", "_prompt_snapshots_by_turn"})
    }
    chain = values.get("_response_chaining")
    if not include_prompts and isinstance(chain, dict):
        values["_response_chaining"] = {
            key: value for key, value in chain.items() if key != "instruction_payload"
        }
    return values


def _selected_export_state(
    state: dict[str, Any],
    keep_ids: set[str],
    *,
    include_prompts: bool = False,
) -> dict[str, Any]:
    serializable = _export_source_values(state, include_prompts=include_prompts)
    selected: dict[str, Any] = {}
    for key, value in serializable.items():
        if key.startswith("_background_") or key == "_accepted_background_receipts":
            scope = state.get("_background_delivery_scope") or ()
            if not scope or str(scope[0]) not in keep_ids:
                continue
        if key == "turns" and isinstance(value, list):
            selected[key] = [
                item
                for item in value
                for turn_id in [_turn_identity(item)]
                if turn_id is not None and str(turn_id) in keep_ids
            ]
        elif key == "history":
            selected[key] = _tail_history_by_turn_id(value, keep_ids)
        elif key == "_turn_evidence_rounds":
            selected[key] = value if str(state.get("_current_turn_id")) in keep_ids else []
        elif key in {
            "_tool_evidence_by_turn",
            "_turn_evidence_rounds_by_turn",
            "_tool_pack_hydration_by_turn",
            "_context_inspector_by_turn",
            "_prompt_snapshots_by_turn",
            "_remote_tool_execution_by_turn",
            "_turn_chain_telemetry_by_turn",
        }:
            selected[key] = _tail_mapping_by_turn_id(value, keep_ids)
        elif key in {
            "_external_invocation_evidence_by_source_call",
            "_shell_execution_by_source_call",
        } and isinstance(value, dict):
            selected_calls = {
                str(entry["call_id"])
                for records in (
                    _tail_mapping_by_turn_id(state.get("_tool_evidence_by_turn"), keep_ids).values()
                )
                if isinstance(records, list)
                for entry in records
                if isinstance(entry, dict) and entry.get("call_id") is not None
            }
            selected[key] = {
                call_id: item for call_id, item in value.items() if str(call_id) in selected_calls
            }
        elif key in {"_prompt_snapshots", "_context_inspector"} and isinstance(value, list):
            selected[key] = [
                item
                for item in value
                for turn_id in [_turn_identity(item)]
                if turn_id is not None and str(turn_id) in keep_ids
            ]
        else:
            selected[key] = value
    return {k: _copy_export_value(v) for k, v in selected.items()}


def _exportable_state_snapshot(
    state: dict[str, Any],
    *,
    tail_turns: int | None = None,
    turn_uid: str | None = None,
    include_prompts: bool = False,
) -> dict[str, Any]:
    """Snapshot session state for export without live runtime handles.

    Live turns attach ``queue.Queue``, asyncio loop hooks, and callbacks that
    embed ``_thread.lock`` objects — ``deepcopy(state)`` on the full dict
    raises ``TypeError`` and breaks ``GET /api/sessions/export`` mid-turn.
    """
    turns = state.get("turns") or []
    keep_ids = _turn_ids_from_tail(turns, tail_turns)
    turn_id = _turn_id_for_uid(turns, turn_uid)
    if turn_uid is not None and not turn_id:
        return _selected_export_state(state, set(), include_prompts=include_prompts)
    if turn_id:
        keep_ids = {turn_id}
    if keep_ids:
        return _selected_export_state(state, keep_ids, include_prompts=include_prompts)
    serializable = _export_source_values(state, include_prompts=include_prompts)
    try:
        return deepcopy(serializable)
    except TypeError:
        out: dict[str, Any] = {}
        for k, v in serializable.items():
            try:
                out[k] = deepcopy(v)
            except TypeError:
                _log.warning("session export: dropping non-serializable key %r", k)
        return out


def _tail_mapping_by_turn_id(value: Any, keep_ids: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or not keep_ids:
        return {}
    return {str(k): v for k, v in value.items() if str(k) in keep_ids}


def _tail_history_by_turn_id(value: Any, keep_ids: set[str]) -> list[Any]:
    if not isinstance(value, list) or not keep_ids:
        return []
    return [
        item
        for item in value
        if isinstance(item, dict)
        and item.get("turn_id") is not None
        and str(item.get("turn_id")) in keep_ids
    ]


def session_export_payload(
    *,
    session_id: str,
    state: dict[str, Any],
    tail_turns: int | None = None,
    include_prompts: bool = False,
) -> dict[str, Any]:
    # Capture lightweight retained source rows before selecting/copying evidence.
    # This is a live collection, not a frozen lifetime billing snapshot.
    source_turns = state.get("turns")
    source_turns = list(source_turns) if isinstance(source_turns, list) else []
    source_counts = {
        "retained_source_turns": len(source_turns),
        "retained_source_completed_turns": sum(
            isinstance(turn, dict) and str(turn.get("status") or "").lower() == "completed"
            for turn in source_turns
        ),
        "retained_source_unknown_status_turns": sum(
            not isinstance(turn, dict) or not turn.get("status") for turn in source_turns
        ),
    }
    snapshot_source = {**state, "turns": source_turns}
    state_snapshot = _exportable_state_snapshot(
        snapshot_source, tail_turns=tail_turns, include_prompts=include_prompts
    )
    tool_evidence_by_turn = state_snapshot.get("_tool_evidence_by_turn") or {}
    history = state_snapshot.get("history") or []
    turns = state_snapshot.get("turns") or []
    applied_tail = False
    if isinstance(tail_turns, int) and tail_turns > 0 and isinstance(turns, list):
        applied_tail = True
        turns = turns[-tail_turns:]
        keep_turn_ids = {
            str(turn_id)
            for turn in turns
            for turn_id in [_turn_identity(turn)]
            if turn_id is not None
        }
        tool_evidence_by_turn = _tail_mapping_by_turn_id(tool_evidence_by_turn, keep_turn_ids)
        history = _tail_history_by_turn_id(history, keep_turn_ids)
        turn_evidence_rounds_by_turn = _tail_mapping_by_turn_id(
            state_snapshot.get("_turn_evidence_rounds_by_turn") or {},
            keep_turn_ids,
        )
        tool_pack_hydration_by_turn = _tail_mapping_by_turn_id(
            state_snapshot.get("_tool_pack_hydration_by_turn") or {},
            keep_turn_ids,
        )
        context_inspector_by_turn = _tail_mapping_by_turn_id(
            state_snapshot.get("_context_inspector_by_turn") or {},
            keep_turn_ids,
        )
        prompt_snapshots_by_turn = _tail_mapping_by_turn_id(
            state_snapshot.get("_prompt_snapshots_by_turn") or {},
            keep_turn_ids,
        )
        remote_tool_execution_by_turn = _tail_mapping_by_turn_id(
            state_snapshot.get("_remote_tool_execution_by_turn") or {},
            keep_turn_ids,
        )
    else:
        turn_evidence_rounds_by_turn = state_snapshot.get("_turn_evidence_rounds_by_turn") or {}
        tool_pack_hydration_by_turn = state_snapshot.get("_tool_pack_hydration_by_turn") or {}
        context_inspector_by_turn = state_snapshot.get("_context_inspector_by_turn") or {}
        prompt_snapshots_by_turn = state_snapshot.get("_prompt_snapshots_by_turn") or {}
        remote_tool_execution_by_turn = state_snapshot.get("_remote_tool_execution_by_turn") or {}
    current_tool_evidence = []
    turn_id = state_snapshot.get("_current_turn_id")
    if (
        state_snapshot.get("_turn_evidence_rounds")
        and isinstance(turn_id, int)
        and isinstance(tool_evidence_by_turn, dict)
    ):
        current_tool_evidence = tool_evidence_by_turn.get(str(turn_id)) or []
    payload = {
        "export_type": "tars_session",
        "export_bounds": {
            **source_counts,
            "selected_turns": len(turns),
            "selected_completed_turns": sum(
                isinstance(turn, dict) and str(turn.get("status") or "").lower() == "completed"
                for turn in turns
            ),
            "requested_tail_turns": tail_turns,
            "turns_truncated": len(turns) < len(source_turns),
            "source_history_scope": "retained_journal_not_lifetime",
            "source_history_completeness": "unknown",
            "usage_scope": "aggregate_usage_not_selected_turns",
            "collection": "live_non_frozen",
        },
        "session_id": state_snapshot.get("session_id", session_id),
        "title": state_snapshot.get("title", ""),
        "created_at": state_snapshot.get("created_at", ""),
        "updated_at": state_snapshot.get("updated_at", ""),
        "working_dir": state_snapshot.get("working_dir", ""),
        "repository_id": state_snapshot.get("repository_id", ""),
        "main_objective": state_snapshot.get("main_objective", ""),
        "current_objective": state_snapshot.get("current_objective", ""),
        "canonical_state_revision": state_snapshot.get("_canonical_state_revision", 0),
        "canonical_constraints": state_snapshot.get("_canonical_constraints") or [],
        "canonical_correction_transition": (
            state_snapshot.get("_canonical_correction_transition") or {}
        ),
        "conversation_transition": state_snapshot.get("_conversation_transition") or {},
        "execution_budget": state_snapshot.get("_execution_budget") or {},
        "modularity_guard_decisions": state_snapshot.get("_modularity_guard_decisions") or {},
        "history": history,
        "turns": turns,
        "turn_evidence_rounds": state_snapshot.get("_turn_evidence_rounds") or [],
        "turn_evidence_rounds_by_turn": turn_evidence_rounds_by_turn,
        "tool_evidence_by_turn": tool_evidence_by_turn,
        "external_invocation_evidence_by_source_call": (
            state_snapshot.get("_external_invocation_evidence_by_source_call") or {}
        ),
        "shell_execution_by_source_call": (
            state_snapshot.get("_shell_execution_by_source_call") or {}
        ),
        "current_tool_evidence": current_tool_evidence,
        "tool_touched_paths": state_snapshot.get("_tool_touched_paths") or [],
        "file_read_counts": state_snapshot.get("_file_read_counts") or {},
        "file_changes": state_snapshot.get("_file_changes") or [],
        "pending_tool": state_snapshot.get("pending_tool"),
        "pending_batch": state_snapshot.get("_pending_batch"),
        "pending_messages": state_snapshot.get("_pending_messages"),
        **compatibility_snapshot(state_snapshot),
        "usage": state_snapshot.get("_usage") or {},
        "usage_calls": state_snapshot.get("_usage_calls") or [],
        "agent_usage": state_snapshot.get("_agent_usage") or {},
        "classifier_usage": state_snapshot.get("_classifier_usage") or {},
        "usage_pr_checkpoint": state_snapshot.get("_usage_pr_checkpoint") or {},
        "context_inspector": state_snapshot.get("_context_inspector") or [],
        "context_inspector_by_turn": context_inspector_by_turn,
        "tool_pack_hydration_by_turn": tool_pack_hydration_by_turn,
        "skills": state_snapshot.get("_skills_runtime") or {},
        "active_model": state_snapshot.get("_active_model_runtime") or {},
        "response_chaining": {
            key: value
            for key, value in (state_snapshot.get("_response_chaining") or {}).items()
            if include_prompts or key != "instruction_payload"
        },
        "pr_review_execution": state_snapshot.get("_pr_review_execution") or {},
        "background_task_ids": state_snapshot.get("_background_task_ids") or [],
        "background_task_receipts": state_snapshot.get("_background_task_receipts") or {},
        "task_workspace_receipts": state_snapshot.get("_task_workspace_receipts") or {},
        "last_pr_checkout": state_snapshot.get("_last_pr_checkout"),
        "background_delivery_scope": state_snapshot.get("_background_delivery_scope"),
        "accepted_background_receipts": (
            state_snapshot.get("_accepted_background_receipts") or {}
        ),
        "background_exploration_evidence": (
            state_snapshot.get("_background_exploration_evidence") or {}
        ),
        "session_inbox": state_snapshot.get("_session_inbox") or [],
        "remote_tool_execution_by_turn": remote_tool_execution_by_turn,
        "restart_resume_recovery": state_snapshot.get("_restart_resume_recovery") or {},
        "turn_chain_telemetry": state_snapshot.get("_turn_chain_telemetry") or {},
        "turn_chain_telemetry_by_turn": state_snapshot.get("_turn_chain_telemetry_by_turn") or {},
    }
    if include_prompts:
        all_snapshots = state_snapshot.get("_prompt_snapshots") or []
        if applied_tail:
            payload["prompt_snapshots"] = [
                r
                for r in all_snapshots
                if isinstance(r, dict)
                and r.get("turn_id") is not None
                and str(r.get("turn_id")) in keep_turn_ids
            ]
        else:
            payload["prompt_snapshots"] = all_snapshots
        payload["prompt_snapshots_by_turn"] = prompt_snapshots_by_turn
    return payload


def turn_export_payload(
    *, session_id: str, state: dict[str, Any], turn_uid: str, include_prompts: bool = False
) -> dict[str, Any] | None:
    """Return evidence and messages for one public turn UUID."""
    state_snapshot = _exportable_state_snapshot(
        state, turn_uid=turn_uid, include_prompts=include_prompts
    )
    turns = state_snapshot.get("turns") or []
    turn = next(
        (item for item in turns if isinstance(item, dict) and item.get("turn_uid") == turn_uid),
        None,
    )
    if turn is None:
        return None
    turn_id = _turn_identity(turn)
    turn_key = str(turn_id)
    history = [
        item
        for item in state_snapshot.get("history", [])
        if isinstance(item, dict) and (
            item.get("turn_uid") == turn_uid or item.get("steering_turn_uid") == turn_uid
        )
    ]
    payload = {
        "session_id": state_snapshot.get("session_id", session_id),
        "title": state_snapshot.get("title", ""),
        "turn": turn,
        "history": history,
    }
    for source_key, output_key in (
        ("_turn_evidence_rounds_by_turn", "turn_evidence_rounds_by_turn"),
        ("_tool_evidence_by_turn", "tool_evidence_by_turn"),
        ("_context_inspector_by_turn", "context_inspector_by_turn"),
        ("_tool_pack_hydration_by_turn", "tool_pack_hydration_by_turn"),
        ("_remote_tool_execution_by_turn", "remote_tool_execution_by_turn"),
        ("_turn_chain_telemetry_by_turn", "turn_chain_telemetry_by_turn"),
    ):
        value = state_snapshot.get(source_key) or {}
        payload[output_key] = {turn_key: value[turn_key]} if turn_key in value else {}
    call_ids = {
        str(entry["call_id"])
        for entry in payload["tool_evidence_by_turn"].get(turn_key, [])
        if isinstance(entry, dict) and entry.get("call_id") is not None
    }
    payload["shell_execution_by_source_call"] = {
        call_id: status
        for call_id, status in (state_snapshot.get("_shell_execution_by_source_call") or {}).items()
        if str(call_id) in call_ids
    }
    if include_prompts:
        payload["prompt_snapshots"] = [
            item
            for item in state_snapshot.get("_prompt_snapshots", [])
            if isinstance(item, dict) and str(item.get("turn_id")) == turn_key
        ]
        snapshots = state_snapshot.get("_prompt_snapshots_by_turn") or {}
        payload["prompt_snapshots_by_turn"] = (
            {turn_key: snapshots[turn_key]} if turn_key in snapshots else {}
        )
    return payload


def session_prompt_export_payload(
    *,
    session_id: str,
    state: dict[str, Any],
    tail_turns: int | None = None,
) -> dict[str, Any]:
    export = session_export_payload(
        session_id=session_id,
        state=state,
        tail_turns=tail_turns,
        include_prompts=True,
    )
    return {
        "session_id": export.get("session_id", session_id),
        "title": export.get("title", ""),
        "created_at": export.get("created_at", ""),
        "updated_at": export.get("updated_at", ""),
        "working_dir": export.get("working_dir", ""),
        "repository_id": export.get("repository_id", ""),
        "turns": export.get("turns", []),
        "export_bounds": export.get("export_bounds", {}),
        "context_inspector_by_turn": export.get("context_inspector_by_turn", {}),
        "prompt_snapshots": export.get("prompt_snapshots", []),
        "prompt_snapshots_by_turn": export.get("prompt_snapshots_by_turn", {}),
    }
