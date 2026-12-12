"""Defined first-write admission provenance without changing the state schema."""
from __future__ import annotations

from typing import Literal

from pydantic import ValidationError

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import Record, RecordTurn


class RequestAdmission(Record):
    request_admission: Literal["primary"]
    source_kind: Literal["user_request", "selected_proposal"] | None = None


def user_record_source_kind(record):
    return (
        "selected_proposal"
        if (record.get("extras") or {}).get("selected_next_action_source") is not None
        else "user_request"
    )


def instruction_source_kind(tree, state, turn_uid):
    """Resolve authority from user admission, never from a derived restriction."""
    from tars.turn_steering import retained_user_records

    if not isinstance(turn_uid, str) or not turn_uid:
        return "recorded_instruction"
    users = [
        entry for entry in retained_user_records(state or {})
        if entry.get("turn_uid") == turn_uid
    ]
    turns = [
        turn for turn in (state or {}).get("turns") or []
        if turn.get("turn_uid") == turn_uid
    ]
    if any(user_record_source_kind(entry) == "selected_proposal" for entry in [*users, *turns]):
        return "selected_proposal"
    source_kind = None
    for receipt in tree.history:
        operation = receipt.operation
        if operation.source.turn_id != turn_uid:
            continue
        metadata = operation.intake_transition or {}
        if primary_record_operation(operation):
            source_kind = RequestAdmission.model_validate(metadata).source_kind
        if metadata.get("primary_turn") is True and (
            metadata.get("selected_scope") is not None
            or metadata.get("selected_continuation") is True
            or metadata.get("selected_new_goal") is True
        ):
            return "selected_proposal"
    if source_kind is not None:
        return source_kind
    if users:
        return "user_request"
    return "recorded_instruction"


def primary_record_operation(operation):
    metadata = operation.intake_transition or {}
    if not isinstance(operation.action, RecordTurn) or "request_admission" not in metadata:
        return False
    try:
        RequestAdmission.model_validate(metadata)
    except ValidationError as error:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "invalid primary request-admission provenance",
        ) from error
    if operation.source.call_id is not None:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "request admission requires a user source",
        )
    return True


def recorded_primary_request(tree, turn_id):
    return any(
        receipt.operation.source.turn_id == turn_id
        and primary_record_operation(receipt.operation)
        for receipt in reversed(tree.history)
    )


def primary_source_record(state, turn_id):
    users = [
        entry for entry in state.get("history") or []
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    marked = [entry for entry in users
              if "request_admission" in (entry.get("extras") or {})]
    if not marked:
        return None
    if len(users) != 1:
        raise ObjectiveRuntimeError("missing_turn_record", "primary user source is not unique")
    try:
        RequestAdmission.model_validate({
            "request_admission": users[0]["extras"]["request_admission"],
        })
    except ValidationError as error:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "invalid primary user-source provenance",
        ) from error
    return users[0]


def register_primary_source(state, entry):
    if primary_source_record(state, entry["turn_uid"]) is not None:
        return
    from tars.server.session_store import session_persistence_authority

    with session_persistence_authority(state) as allowed:
        if not allowed:
            raise ObjectiveRuntimeError("stale_session", "primary source session was replaced")
        entry.setdefault("extras", {}).update(
            RequestAdmission(request_admission="primary").model_dump(exclude_none=True),
        )
        checkpoint = state.get("_session_checkpoint")
        if callable(checkpoint):
            checkpoint()


def primary_instruction_history(tree, operation, state):
    from tars.agentic.primary.primary_turn_scope import instruction_history
    from tars.turn_steering import retained_user_records

    entries = instruction_history(tree, operation)
    recorded = {item.source.turn_id for item in tree.interpretations.values()}
    ids = {entry["id"] for entry in entries}
    seen = set()
    users = retained_user_records(state)
    for user in users:
        if not isinstance(user, dict) or user.get("role") != "user":
            continue
        uid, text = user.get("turn_uid"), user.get("content")
        if (not isinstance(uid, str) or not uid or uid in recorded
                or not isinstance(text, str) or not text):
            continue
        source_id = f"user-request:{uid}"
        if source_id in seen:
            raise ObjectiveRuntimeError(
                "missing_turn_record", "unrecorded user source is not unique",
            )
        seen.add(source_id)
        if source_id in ids:
            continue
        ids.add(source_id)
        entries.append({
            "id": source_id, "source_id": source_id, "source_turn_uid": uid,
            "scope": "conversation", "excerpt": text[:200],
            "omitted_chars": max(0, len(text) - 200),
        })
    # Legacy unrecorded requests can predate the current lineage.
    order = {
        user.get("turn_uid"): index for index, user in enumerate(users)
        if isinstance(user, dict) and user.get("role") == "user"
    }
    entries.sort(key=lambda entry: order.get(entry.get("source_turn_uid"), -1))
    return entries
