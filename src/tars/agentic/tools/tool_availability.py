"""Preserve capability failures without changing task scope or permissions."""

import json
from datetime import UTC, datetime

from tars.runtime_context import turn_resources
from tars.tool_availability import availability_message, parse_tool_availability


def current_tool_notices(state):
    if not state.get("_current_turn_uid"):
        return []
    return next((
        (turn.get("extras") or {}).get("tool_availability", [])
        for turn in reversed(state.get("turns") or [])
        if (turn.get("turn_id"), turn.get("turn_uid")) == (
            state.get("_current_turn_id"), state.get("_current_turn_uid"),
        )
    ), [])


def record_tool_availability(state, names, results, on_progress=None, *, turn_id=None):
    if state is None or not state.get("_current_turn_uid"):
        return
    if turn_id is not None and turn_id != state.get("_current_turn_id"):
        return
    turn = next((
        turn for turn in reversed(state.get("turns") or [])
        if (turn.get("turn_id"), turn.get("turn_uid")) == (
            state.get("_current_turn_id"), state.get("_current_turn_uid"),
        )
    ), None)
    if turn is None:
        return
    for result in results:
        call_id = result.get("tool_call_id")
        receipt = parse_tool_availability(result.get("content"), names.get(call_id))
        if receipt is None or not call_id:
            continue
        notices = turn.setdefault("extras", {}).setdefault("tool_availability", [])
        existing = next((item for item in notices
                         if (item["tool"], item["reason"]) == (
                             receipt["tool"], receipt["reason"],
                         )), None)
        if existing is not None:
            if call_id not in existing["call_ids"]:
                existing.setdefault("call_observations", [{
                    "call_id": existing["call_ids"][0], "recorded_at": existing["recorded_at"],
                }])
                existing["call_ids"].append(call_id)
                existing["call_observations"].append({
                    "call_id": call_id, "recorded_at": datetime.now(UTC).isoformat(),
                })
            continue
        recorded_at = datetime.now(UTC).isoformat()
        notice = {
            **receipt, "turn_uid": turn["turn_uid"], "call_ids": [call_id],
            "recorded_at": recorded_at,
            "call_observations": [{"call_id": call_id, "recorded_at": recorded_at}],
            "user_message": availability_message(
                receipt["tool"], receipt["reason"], receipt.get("diagnostics"),
            ),
        }
        notices.append(notice)
        progress = on_progress or turn_resources(state).on_progress
        if callable(progress):
            progress(notice["user_message"])


def tool_availability_context(state):
    notices = current_tool_notices(state)
    if not notices:
        return ""
    return (
        "\n<tool_availability>\n"
        "These are observed capability failures, not empty search results or proof that "
        "a source does not exist. Disclose any material coverage limit in the answer. "
        "Continue independent authorized work where useful; do not silently downgrade "
        "the evidence standard or start environment repair outside the user's request. "
        "Do not guess VPN, credentials, or another cause without evidence. "
        "The user may choose recovery; the outage grants no new permission.\n"
        + json.dumps([{
            "tool": item["tool"], "reason": item["reason"],
            "source_call_id": item["call_ids"][0], "failed_calls": len(item["call_ids"]),
        } for item in notices])
        + "\n</tool_availability>\n"
    )
