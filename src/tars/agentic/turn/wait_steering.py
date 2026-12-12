"""Answer accepted user messages on the primary thread while a remote tool runs."""
from __future__ import annotations

import json
import logging

from tars.runtime_context import turn_resources, turn_scratch
from tars.turn_steering import (
    STEERING_PENDING,
    accept_steering_input,
    refresh_steering_input,
    reset_steering_context,
    steering_ids,
    steering_lock,
    steering_pending,
)

_log = logging.getLogger("tars.agentic")


def install_wait_responder(state, emit=None):
    turn_uid, turn_ref = state.get("_current_turn_uid"), state.get("_turn_token")
    if emit is None:
        from tars.agentic.turn.turn_loop_events import make_turn_event_emitter

        emit = make_turn_event_emitter(
            state=state, on_progress=turn_resources(state).on_progress,
            streaming_text=state.setdefault("_streaming_text", []),
            reasoning_chunks=state.setdefault("_reasoning_stream_chunks", []),
            event_queue=None,
        )
    turn_resources(state).on_remote_wait = lambda owner, pending, waiting_ref: (
        _respond(state, pending, emit, turn_uid, turn_ref)
        if owner is state and waiting_ref == turn_ref else None
    )


def _respond(state, pending, emit, turn_uid, turn_ref):
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

    def current():
        return state.get("_current_turn_uid") == turn_uid and not _turn_was_invalidated(state, turn_ref)

    from tars.agentic.context.response_chaining import response_chaining_mode
    from tars.agentic.model.active_model_state import active_model_payload
    from tars.agentic.model.session_model import session_model_for_state
    from tars.agentic.model.tpm_route import agentic_context_total_chars
    from tars.agentic.objective.objective_result_fence import fenced_call_llm
    from tars.agentic.turn.run_loop_helpers import extract_function_calls, response_message_records
    from tars.agentic.turn.turn_commentary import commentary_count, publish_unstreamed_commentary
    from tars.agentic.turn.turn_loop_instructions import build_turn_instructions
    from tars.server.client_model_recovery import client_model_connection_needed

    with steering_lock(state):
        if (not current() or not steering_pending(state)
                or state.get("_objective_delegation") is not None):
            return
        turn = next((turn for turn in state.get("turns") or []
                     if turn.get("turn_uid") == turn_uid), {})
        if turn.get("status") != "pending":
            return
        scratch = turn_scratch(state)
        ids = steering_ids(state)
        if not ids:
            return
        replies = (turn.get("extras") or {}).get("steering_replies") or []
        if any(reply.get("through_message_id") == ids[-1] for reply in replies):
            return
        if scratch.get("_wait_steering_attempted_ids") == ids:
            return
        active = active_model_payload(state)
        model = session_model_for_state(state) or active.get("model") or state.get("_agentic_model")
        if not model or client_model_connection_needed(state):
            return
        scratch["_wait_steering_attempted_ids"] = list(ids)
        user_text = state.get("_current_user_text") or state.get("_pending_user_text") or ""
        inputs = refresh_steering_input(state, user_text)
        instructions, segments = build_turn_instructions(state, user_text)
    pending_text = (
        "\n\nA previously admitted remote operation is still awaiting its result. "
        "Pending call IDs: " + json.dumps(pending) + ". "
        "Answer the newest in-turn user message now as public commentary using "
        "the available evidence. Distinguish the last observation from current "
        "external state. Do not emit terminal controls or claim the operation "
        "finished, stopped, or was changed. No tools are available in this response. "
        "The same operation and its lease remain active; do not propose resubmitting it."
    )
    instructions += pending_text
    first_message = commentary_count(state)
    iteration = int(active.get("iteration") or 1)

    def reply_event(event):
        with steering_lock(state):
            if not current():
                return
            if event.get("type") == "commentary_delta":
                attempted = scratch.get("_steering_attempted_ids") or ids
                event = {**event, "after_user_turn_uid": f"steering:{attempted[-1]}"}
            emit(event)

    if not current():
        return
    reply_event({"type": "progress", "text": "Answering your message while the remote operation continues."})
    response = fenced_call_llm(
        state, iteration=iteration, model=model,
        effort=active.get("reasoning_effort") or "medium",
        instructions=instructions, input_items=inputs, tools_for_turn=[],
        user_text=user_text, sid=str(state.get("session_id") or state.get("id")),
        chain_mode=response_chaining_mode(),
        route_context_chars=agentic_context_total_chars(instructions, inputs, tools=[]),
        instruction_segments=[*segments.telemetry_segments(), ("wait_steering", pending_text)],
        emit=reply_event, commentary_only=True,
        expected_steering_ids=tuple(ids), turn_ref=turn_ref,
    )
    with steering_lock(state):
        if not current():
            return
        if response is STEERING_PENDING:
            scratch.pop("_wait_steering_attempted_ids", None)
            return
        if response is None:
            detail = state.pop("assistant_text", "") or "The model could not answer the in-turn message."
            emit({"type": "progress", "text": detail})
            return
        if getattr(response, "status", None) not in {None, "completed"}:
            emit({"type": "progress", "text": "The in-turn response was incomplete; the operation remains active."})
            return
        if extract_function_calls(response.output):
            emit({"type": "progress", "text": (
                "The in-turn reply requested an unavailable tool; no new operation "
                "was executed. The original remote operation remains active."
            )})
            return
        texts = []
        for message in response_message_records(response.output):
            text = "".join(part.get("text", part.get("refusal", "")) for part in message["content"])
            if not text.strip():
                continue
            publish_unstreamed_commentary(
                state, iteration, message["id"], text, reply_event, first_message,
            )
            texts.append(text)
        if not texts:
            emit({
                "type": "progress",
                "text": "The in-turn response contained no answer; the operation remains active.",
            })
            return
        delivered = list(scratch.get("_steering_attempted_ids") or ids)
        turn = next(turn for turn in state["turns"] if turn.get("turn_uid") == turn_uid)
        turn.setdefault("extras", {}).setdefault("steering_replies", []).append({
            "through_message_id": delivered[-1], "text": "\n\n".join(texts),
            "response_id": getattr(response, "id", None),
        })
        accept_steering_input(state, delivered)
        # The unresolved tool call cannot continue through this reply's provider chain.
        reset_steering_context(state)
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()
