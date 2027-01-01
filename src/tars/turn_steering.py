"""Durable user messages within one turn; prompt assembly never consumes them."""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID

from tars.runtime_context import turn_scratch

STEERING_PENDING = object()


def steering_lock(state):
    from tars.server.session_store import session_save_lock

    return session_save_lock(str(state.get("session_id") or state.get("id") or id(state)))


def steering_messages(state, turn_uid=None):
    uid = turn_uid or state.get("_current_turn_uid")
    turn = next((turn for turn in state.get("turns") or []
                 if turn.get("turn_uid") == uid), None)
    return list((turn.get("extras") or {}).get("steering_messages") or []) if turn else []


def steering_ids(state):
    return [message["steering_message_id"] for message in steering_messages(state)]


def retained_user_records(state):
    users = [entry for entry in state.get("history") or [] if entry.get("role") == "user"]
    known = {entry.get("turn_uid"): entry for entry in users}
    for turn in state.get("turns") or []:
        for message in (turn.get("extras") or {}).get("steering_messages") or []:
            previous = known.get(message["turn_uid"])
            if previous is not None:
                if previous.get("content") != message["content"]:
                    raise ValueError("retained steering source changed")
                continue
            known[message["turn_uid"]] = message
            users.append(message)
    return users


def current_user_records(state, turn_uid=None):
    uid = turn_uid or state.get("_current_turn_uid")
    return [
        entry for entry in state.get("history") or []
        if entry.get("role") == "user" and entry.get("turn_uid") == uid
    ] + steering_messages(state, uid)


def current_quote_matches(state, quote, turn_uid=None, *, direct=False):
    from tars.source_quotes import source_quote

    return bool(quote and quote.strip()) and any(
        source_quote(entry.get("content", ""), quote) is not None
        and (not direct or not (entry.get("extras") or {}).get("selected_next_action_source"))
        for entry in current_user_records(state, turn_uid)
    )


def apply_steering_event(state, event):
    if not isinstance(event, dict) or event.get("kind") != "turn_steering":
        return
    turn = next((turn for turn in state.get("turns") or []
                 if turn.get("turn_uid") == event["turn_uid"]), None)
    if turn is None:
        raise ValueError("steering recovery requires its original turn")
    message = event["message"]
    messages = turn.setdefault("extras", {}).setdefault("steering_messages", [])
    existing = next((entry for entry in messages
                     if entry["steering_message_id"] == message["steering_message_id"]), None)
    if existing is not None:
        if existing != message:
            raise ValueError("steering message identity changed")
        return
    messages.append(deepcopy(message))
    from tars.agentic.context.session_summary import _SESSION_HISTORY_GUARD

    with _SESSION_HISTORY_GUARD:
        state.setdefault("history", []).append(deepcopy(message))


def accept_steering(state, message_id, text, attachments):
    message_id = str(UUID(message_id))
    from tars.server.session_store import session_persistence_authority

    with session_persistence_authority(state) as allowed:
        if not allowed:
            raise ValueError("session is no longer active")
        for turn in state.get("turns") or []:
            for entry in (turn.get("extras") or {}).get("steering_messages") or []:
                if entry["steering_message_id"] != message_id:
                    continue
                if entry["content"] != text or entry.get("_images", []) != attachments:
                    raise ValueError("message ID already belongs to different content")
                return {"message_id": message_id, "turn_uid": turn["turn_uid"]}
        uid = state.get("_current_turn_uid")
        turn = next((turn for turn in state.get("turns") or []
                     if turn.get("turn_uid") == uid), None)
        if (turn is None or not state.get("_turn_in_flight")
                or state.get("_terminal_steering_fence") == uid
                or turn.get("status") != "pending"):
            raise ValueError("no active turn accepting messages")
        journal = state.get("_session_journal")
        if not callable(journal):
            raise RuntimeError("durable steering journal is unavailable")
        entry = {
            "role": "user", "content": text, "_images": deepcopy(attachments),
            "turn_id": turn["turn_id"], "turn_uid": f"steering:{message_id}",
            "steering_turn_uid": uid, "steering_message_id": message_id,
            "accepted_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        event = {"kind": "turn_steering", "turn_uid": uid, "message": entry}
        journal(event)
        apply_steering_event(state, event)
        sid = str(state.get("session_id") or "")
        if sid:
            from tars.transcripts import append_event

            append_event(sid, {
                "role": "user", "content": text, "turn_id": turn["turn_id"],
                "turn_uid": entry["turn_uid"], "steering_turn_uid": uid,
            })
        return {"message_id": message_id, "turn_uid": uid}


def steering_pending(state):
    return steering_ids(state) != turn_scratch(state).get("_steering_model_ids", [])


def claim_terminal_steering(state, *, model_failed=False, allow_unprocessed=False):
    """Close admission before a terminal operation, or return to the model.

    A failed provider request can end after attempting all accepted messages;
    this never acknowledges them as successfully delivered.
    A blocked runtime response can retain unprocessed messages without a model call.
    """
    with steering_lock(state):
        covered = turn_scratch(state).get(
            "_steering_attempted_ids" if model_failed else "_steering_model_ids", [],
        )
        if steering_ids(state) != covered and not allow_unprocessed:
            return False
        state["_terminal_steering_fence"] = state.get("_current_turn_uid")
        return True


def release_terminal_steering(state):
    """Reopen steering when a terminal contract was rejected before publication."""
    with steering_lock(state):
        if state.get("_terminal_steering_fence") == state.get("_current_turn_uid"):
            state.pop("_terminal_steering_fence", None)


def prepare_steering_input(state, *, chained):
    from tars.attachments import images_from_attachments

    with steering_lock(state):
        messages = deepcopy(steering_messages(state))
    scratch = turn_scratch(state)
    known = set(scratch.get("_steering_provider_ids") or []) if chained else set()
    ids = tuple(message["steering_message_id"] for message in messages)
    result = []
    turn = next((turn for turn in state.get("turns") or []
                 if turn.get("turn_uid") == state.get("_current_turn_uid")), {})
    replies = (turn.get("extras") or {}).get("steering_replies") or []
    for message in messages:
        if message["steering_message_id"] in known:
            continue
        text = (
            f"User message during this turn (source_id=user-request:{message['turn_uid']}):\n"
            + message["content"]
        )
        images = images_from_attachments(message.get("_images") or [])
        content = [{"type": "input_text", "text": text}, *[
            {"type": "input_image", "image_url": image["data_url"]}
            for image in images if image.get("data_url")
        ]] if images else text
        result.append({"role": "user", "content": content})
        # These items end the request, and current Claude models reject a trailing
        # assistant message, so the reply is replayed as a note about what was sent.
        result.extend(
            {"role": "developer", "content": (
                "You already sent the user this reply to their in-turn messages so far, while "
                "a tool call was still running. Results above may be newer than the reply:\n"
                + reply["text"]
            )}
            for reply in replies
            if reply.get("through_message_id") == message["steering_message_id"]
        )
    return result, ids


def accept_steering_input(state, ids):
    scratch = turn_scratch(state)
    scratch["_steering_model_ids"] = list(ids)
    scratch["_steering_provider_ids"] = list(ids)


def reset_steering_context(state):
    from tars.agentic.context.response_chaining import ChainResetReason, reset_response_chain_candidate

    state.pop("_objective_model_origin", None)
    state["assistant_text"] = ""
    reset_response_chain_candidate(state, reason=ChainResetReason.USER_STEERING)
    turn_scratch(state)["_response_chaining_next_input"] = "full_replay"


def refresh_steering_input(state, user_text):
    from tars.agentic.context.iteration_input import _build_iteration_input

    reset_steering_context(state)
    return _build_iteration_input(state, user_text)
