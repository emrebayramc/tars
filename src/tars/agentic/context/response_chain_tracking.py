"""Keep collected tool receipts distinct from successful provider submissions."""
from __future__ import annotations

import json
from enum import StrEnum
from typing import Any


def record_chain_failure(
    info: dict[str, Any],
    *,
    reason: StrEnum,
    failure_detail: str,
    iteration: int | None,
) -> dict[str, Any]:
    """Preserve provider continuity failures for the current turn export."""
    failure: dict[str, Any] = {"reason": reason.value}
    detail = str(failure_detail or "").strip()
    if detail:
        failure["detail"] = detail[:2_000]
    if isinstance(iteration, int):
        failure["iteration"] = iteration
    history = [
        item for item in info.get("continuity_failures") or [] if isinstance(item, dict)
    ]
    history.append(failure)
    info["continuity_failure"] = failure
    info["continuity_failures"] = history[-8:]
    return info


def _collected_output_fields(info: dict[str, Any], tool_call_ids: list[str]) -> dict[str, Any]:
    collected = list(info.get("collected_tool_call_ids")
                     or info.get("satisfied_tool_call_ids") or [])
    collected = list(dict.fromkeys([*collected, *tool_call_ids]))
    # Compatibility with persisted sessions: satisfied has always meant collected.
    return {"collected_tool_call_ids": collected, "satisfied_tool_call_ids": collected}


def record_collected_tool_outputs(state: dict[str, Any], tool_call_ids: list[str]) -> None:
    info = state.get("_response_chaining")
    if isinstance(info, dict):
        info.update(_collected_output_fields(info, tool_call_ids))


def terminal_output_updates(state: dict[str, Any], decision) -> dict[str, Any]:
    """Publish the receipt atomically with the accepted terminal answer."""
    from tars.agentic.terminal.terminal_transport import TERMINAL_TOOL_NAME
    from tars.runtime_context import turn_scratch

    source = turn_scratch(state).get("_terminal_response_source")
    info = state.get("_response_chaining")
    if decision is None or not source or not info:
        return {}
    calls = source["function_calls"]
    if (len(calls) != 1 or calls[0]["name"] != TERMINAL_TOOL_NAME
            or source["turn_uid"] != state.get("_current_turn_uid")
            or info.get("candidate_turn_id") != state.get("_current_turn_id")
            or info.get("candidate_response_id") != source["response_id"]):
        return {}
    call_id = calls[0]["call_id"]
    if call_id not in info.get("required_tool_call_ids", []):
        raise ValueError("terminal receipt does not belong to the current response candidate")
    return {"_response_chaining": {
        **info,
        **_collected_output_fields(info, [call_id]),
        "terminal_output": {
            "type": "function_call_output", "call_id": call_id,
            "output": json.dumps({"status": "accepted", "decision_status": decision.status}),
        },
    }}


def record_submitted_input(
    state: dict[str, Any], prepared, *, acknowledge_steering: bool = True,
) -> None:
    from tars.agentic.evidence.evidence_delta import accept_evidence_update
    from tars.agentic.subagents.background_delivery import accept_background_delivery
    from tars.agentic.tools.session_messages import accept_session_messages
    from tars.turn_steering import accept_steering_input

    items = prepared.items
    accept_background_delivery(state, items)
    accept_session_messages(state, items)
    accept_evidence_update(state, items)
    if acknowledge_steering:
        accept_steering_input(state, prepared.steering_ids)
    info = state.get("_response_chaining")
    if not isinstance(info, dict):
        return
    submitted = [item["call_id"] for item in items
                 if item.get("type") == "function_call_output" and item.get("call_id")]
    info["submitted_tool_call_ids"] = list(dict.fromkeys([
        *(info.get("submitted_tool_call_ids") or []), *submitted,
    ]))


def pending_output_items(state: dict[str, Any], required: set[str]) -> list[dict[str, Any]]:
    """Read candidate receipts from authoritative evidence, not compacted replay.

    AskQuestion's initial receipt only says the card was displayed. Its output
    must carry the resolved answer when the paused request is first continued.
    FinishTurn's receipt is stored with its accepted response candidate.
    """
    info = state.get("_response_chaining") or {}
    by_turn = state.get("_tool_evidence_by_turn") or {}
    turn = info.get("candidate_turn_id")
    entries = list(by_turn.get(str(turn), by_turn.get(turn, [])))
    entries.extend(state.get("_turn_function_chain") or [])
    receipts = {str(entry.get("call_id")): entry for entry in entries
                if isinstance(entry, dict) and str(entry.get("call_id")) in required}
    terminal = info.get("terminal_output")
    if terminal is not None and terminal["call_id"] in required:
        receipts[terminal["call_id"]] = {
            "call_id": terminal["call_id"], "name": "FinishTurn", "output": terminal["output"],
        }
    answers = state.get("_resolved_question_answers") or []
    outputs = []
    from tars.agentic.tools.tool_image_input import function_output
    from tars.agentic.workspace.read_evidence import current_read_call_ids, stale_read_output

    current_reads = current_read_call_ids(state) if any(
        entry.get("name") == "Read" for entry in receipts.values()
    ) else set()
    for call_id in sorted(required):
        entry = receipts.get(call_id)
        if entry is None:
            continue
        output = stale_read_output(state, entry, current_ids=current_reads)
        if output is None:
            output = str(entry.get("output") or "")
        if entry.get("name") == "AskQuestion" and answers:
            arguments = json.loads(entry.get("arguments_json") or "{}")
            question_ids = {question.get("id") for question in arguments.get("questions", [])}
            answer_ids = {answer.get("question_id") for answer in answers}
            if question_ids and question_ids == answer_ids:
                output = json.dumps({"status": "answered", "answers": answers}, ensure_ascii=False)
        outputs.append({"type": "function_call_output", "call_id": call_id,
                        "output": function_output(
                            call_id, output, state, tool_name=str(entry.get("name") or "")
                        )})
    return outputs
