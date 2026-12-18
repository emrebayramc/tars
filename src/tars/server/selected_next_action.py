"""Validate the explicit next-action selection against recorded conversation data."""
from __future__ import annotations

import json
import logging
from typing import Any

_log = logging.getLogger("tars.server")


def parse_selected_action(value: str) -> tuple[str, str]:
    """Decode an explicit user selection: JSON with the source turn UID and scope."""
    if not isinstance(value, str) or not value:
        raise ValueError("Invalid next-action source.")
    try:
        selection = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid next-action selection.") from exc
    if (
        not isinstance(selection, dict) or set(selection) != {"turn_uid", "scope"}
        or not isinstance(selection["turn_uid"], str) or not selection["turn_uid"]
        or not isinstance(selection["scope"], str)
        or selection["scope"] not in {"continuation", "correction", "new_goal"}
    ):
        raise ValueError("Invalid next-action selection.")
    return selection["turn_uid"], selection["scope"]


def _failed_attempts_only(state, entries, text):
    if len(entries) % 2:
        return False
    turns = {turn.get("turn_uid"): turn for turn in state.get("turns") or []
             if isinstance(turn, dict)}
    evidence = state.get("_tool_evidence_by_turn") or {}
    remote = state.get("_remote_tool_execution_by_turn") or {}
    for index in range(0, len(entries), 2):
        user, assistant = entries[index:index + 2]
        turn_uid = user.get("turn_uid")
        turn = turns.get(turn_uid) or {}
        turn_id = str(turn.get("turn_id") or "")
        if (
            user.get("role") != "user" or user.get("content") != text
            or assistant.get("role") != "assistant" or assistant.get("turn_uid") != turn_uid
            or not turn_uid or not turn_id or turn.get("status") != "failed"
            or evidence.get(turn_id) or remote.get(turn_id)
        ):
            return False
    return not state.get("pending_tool") and not state.get("_tool_calls_pending")


def _validate_selected_work(state, work, text):
    if (
        not isinstance(work, dict) or work.get("text") != text
        or not isinstance(work.get("root_id"), str)
        or not isinstance(work.get("node_id"), str)
        or type(work.get("revision")) is not int
    ):
        raise ValueError("The selected work is no longer available.")
    from tars.agentic.objective.objective_storage import storage_for_state

    storage = storage_for_state(state)
    if storage is None:
        raise ValueError("The selected work is no longer available.")
    tree = storage.runtime(state["session_id"]).resume()
    node = tree.nodes.get(work["node_id"])
    if (
        tree.revision < work["revision"]
        or tree.focused_root_id != work["root_id"]
        or tree.active_node_id != work["node_id"]
        or node is None or node.status != "active" or node.outcome.strip() != text
    ):
        raise ValueError("The selected work is no longer the active objective.")


def validate_selected_next_action(
    state: dict[str, Any], source_turn_uid: str, text: str, *,
    current_turn_uid: str = "", selected_scope: str,
) -> tuple[str, str]:
    if (not isinstance(source_turn_uid, str) or not source_turn_uid
            or len(source_turn_uid) > 128 or not text.strip()):
        raise ValueError("Invalid next-action source.")
    history = state.get("history") or []
    preceding = [
        entry for entry in history
        if isinstance(entry, dict) and entry.get("role") in {"user", "assistant"}
        and entry.get("turn_uid") != current_turn_uid
    ]
    if not preceding:
        raise ValueError("The selected next action is no longer available.")
    sources = [
        (index, entry) for index, entry in enumerate(preceding)
        if entry.get("role") == "assistant" and entry.get("turn_uid") == source_turn_uid
    ]
    if len(sources) != 1:
        raise ValueError("The selected next action is no longer available.")
    index, source = sources[0]
    turns = state.get("turns") or []
    matches = [
        turn for turn in turns
        if isinstance(turn, dict) and turn.get("turn_uid") == source_turn_uid
    ]
    extras = source.get("extras") or {}
    offer = extras.get("next_action") if isinstance(extras, dict) else None
    work = extras.get("selected_work") if isinstance(extras, dict) else None
    kind = offer.get("kind") if isinstance(offer, dict) else None
    if kind == "execute" and offer.get("basis") is not None and selected_scope != offer.get("scope"):
        raise ValueError("Select the relationship offered for this action, or send a new direct request.")
    if kind == "wait":
        raise ValueError("This follow-up is waiting for its recorded prerequisite, not ready to execute.")
    if kind == "input":
        raise ValueError("The next action asks for user input, not execution.")
    expected = (
        offer.get("text") if kind == "execute" else
        work.get("text") if isinstance(work, dict) else None
    )
    if (
        source.get("role") != "assistant"
        or source.get("turn_uid") != source_turn_uid
        or len(matches) != 1
        or matches[0].get("status") != "completed"
        or expected != text
        or (kind == "execute" and not str(source.get("content") or "").rstrip().endswith(
            f"Next action: {text}",
        ))
        or (preceding[index + 1:] and not _failed_attempts_only(
            state, preceding[index + 1:], text,
        ))
    ):
        raise ValueError("The selected next action does not match the latest completed turn.")
    if kind != "execute":
        if selected_scope != "continuation":
            raise ValueError("Selected work can only continue its current objective.")
        _validate_selected_work(state, work, text)
        return "execute", "continuation"
    return "execute", offer.get("scope")


def selected_action_error_response(state, source_turn_uid, text, *, has_attachments=False, has_answers=False):
    if not source_turn_uid:
        return None
    if (has_attachments or has_answers or state.get("pending_tool")
            or state.get("_pending_plan") or state.get("_pending_questions")):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            {"error": "The selected action cannot replace a pending approval or answer."}, status_code=400
        )
    try:
        source_uid, scope = parse_selected_action(source_turn_uid)
        validate_selected_next_action(state, source_uid, text, selected_scope=scope)
    except ValueError as exc:
        from fastapi.responses import JSONResponse

        _log.warning("selected next action rejected: %s", exc)
        return JSONResponse({"error": "Invalid selected next action."}, status_code=400)
    return None
