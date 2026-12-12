from __future__ import annotations

from typing import Any

from tars.agentic.evidence.evidence_packet import inherited_exact_call_ids
from tars.agentic.evidence.invocation_evidence import format_correction_invocation_evidence
from tars.agentic.turn.turn_compaction import compact_replay_prefix, compaction_for_state
from tars.runtime_context import turn_scratch


def _model_facing_replay_state(state: dict[str, Any]) -> dict[str, Any]:
    """Project inherited evidence without changing authoritative local state."""
    chain = state.get("_turn_function_chain") or []
    if not any(isinstance(entry, dict) and entry.get("inherited") for entry in chain):
        return state
    exact_ids = inherited_exact_call_ids(state, chain)
    projected_chain = [
        entry
        for entry in chain
        if isinstance(entry, dict)
        and (not entry.get("inherited") or str(entry.get("call_id") or "") in exact_ids)
    ]
    projected = dict(state)
    projected["_turn_function_chain"] = projected_chain
    projected["_replay_probe"] = True
    turn_scratch(projected)["_replay_demoted_call_ids"] = set(
        turn_scratch(state).get("_replay_demoted_call_ids") or set()
    )
    projected["_tool_result_context_pinned_call_ids"] = list(
        dict.fromkeys(
            [
                *(
                    state.get("_tool_result_context_pinned_call_ids")
                    if isinstance(state.get("_tool_result_context_pinned_call_ids"), list)
                    else []
                ),
                *sorted(exact_ids),
            ]
        )
    )
    compaction = compaction_for_state(state)
    turn_scratch(projected).pop("_turn_compaction", None)
    if compaction:
        retained_ids = {str(entry.get("call_id")) for entry in projected_chain}
        before_index = sum(
            str(entry.get("call_id")) in retained_ids
            for entry in chain[:compaction["up_to_index"]]
        )
        compact_replay_prefix(projected, before_index)
    return projected


def _build_iteration_input(state: dict[str, Any], user_text: str) -> list[dict[str, Any]]:
    """History and tool replay before provider-specific runtime context is added.

    Deferred access through the package module preserves the existing public
    helper surface while keeping this focused input-assembly seam acyclic.
    """
    import tars.agentic.context.history_input as _history_input
    import tars.agentic.context.replay_evidence as _replay_evidence
    import tars.agentic.evidence.action_log as _action_log
    from tars.agentic.turn.turn_compaction import _maybe_update_turn_compaction

    _maybe_update_turn_compaction(state)
    base = _history_input._build_input(state, user_text)
    replay_state = _model_facing_replay_state(state)
    compaction = compaction_for_state(replay_state)
    if compaction:
        # History ends with the current user request. Receipts must not impersonate it.
        base.insert(len(base) - 1, {
            "role": "assistant",
            "content": "<tool_receipt_excerpts>\n" + compaction["summary"]
            + "\n</tool_receipt_excerpts>",
        })
    invocation_evidence = format_correction_invocation_evidence(state)
    if invocation_evidence:
        base.append({"role": "user", "content": invocation_evidence})
    from tars.skills.runtime_state import restore_active_skill_replay

    replay = restore_active_skill_replay(
        replay_state, _replay_evidence.format_function_chain_replay(replay_state),
    )
    if replay:
        base.extend(replay)
    no_change_reminder = _action_log._evidence_no_change_reminder(state)
    if no_change_reminder:
        base.append({"role": "user", "content": no_change_reminder})
    return base
