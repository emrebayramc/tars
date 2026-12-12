from __future__ import annotations

import queue
from collections.abc import Callable
from typing import Any

from tars.runtime_context import turn_resources
from tars.turn_steering import steering_lock


def make_turn_finisher(
    state: dict[str, Any],
    action_log: list[str],
    emit: Callable[[dict[str, Any]], None],
    turn_ref: object,
    compress_action_log: Callable[..., Any],
    turn_was_invalidated: Callable[..., bool],
) -> Callable[..., bool]:
    from tars.agentic.turn.turn_loop_terminal import publish_terminal_response

    def finish(
        text: str, *, event_type: str = "done", updates: dict[str, Any] | None = None,
        before_publish: Callable[[], None] | None = None,
        allow_unprocessed_steering: bool = False,
    ) -> bool:
        return publish_terminal_response(
            state, text, action_log, compress_action_log, emit,
            turn_was_invalidated, turn_ref, event_type=event_type,
            updates=updates, before_publish=before_publish,
            allow_unprocessed_steering=allow_unprocessed_steering,
        )

    return finish


def make_turn_event_emitter(
    *,
    state: dict[str, Any],
    on_progress: Callable[[str], None] | None,
    streaming_text: list[str],
    reasoning_chunks: list[str],
    event_queue: queue.Queue | None,
) -> Callable[[dict[str, Any]], None]:
    """Create the per-turn event sink shared by streaming and tool execution."""

    def emit(event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if on_progress and event_type == "progress":
            on_progress(event.get("text", ""))
        if event_type == "reasoning_delta":
            reasoning_chunks.append(event.get("text", "") or "")
            signal_fn = turn_resources(state).signal_sse
            if signal_fn:
                signal_fn()
        if event_type == "text_delta":
            streaming_text.append(event.get("text", ""))
            signal_fn = turn_resources(state).signal_sse
            if signal_fn:
                signal_fn()
        if event_type == "commentary_delta":
            with steering_lock(state):
                turn = next((turn for turn in state.get("turns") or []
                             if turn.get("turn_uid") == state.get("_current_turn_uid")), None)
                if turn is not None:
                    messages = turn.setdefault("extras", {}).setdefault("commentary_messages", [])
                    message_id = event["id"]
                    if not messages or messages[-1]["id"] != message_id:
                        steering = (turn.get("extras") or {}).get("steering_messages") or []
                        anchor = steering[-1]["turn_uid"] if steering else turn["turn_uid"]
                        requested_anchor = event.get("after_user_turn_uid")
                        if requested_anchor in {turn["turn_uid"], *(item["turn_uid"] for item in steering)}:
                            anchor = requested_anchor
                        messages.append({
                            "id": message_id, "text": "", "after_user_turn_uid": anchor,
                        })
                    messages[-1]["text"] += event["text"]
                    item = {"id": message_id, "delta": event["text"]}
                    anchor = messages[-1].get("after_user_turn_uid")
                    if isinstance(anchor, str) and anchor:
                        item["after_user_turn_uid"] = anchor
                    state.setdefault("_commentary_events", []).append(item)
                    signal_fn = turn_resources(state).signal_sse
                    if signal_fn:
                        signal_fn()
        if event_queue is not None:
            event_queue.put(event)

    return emit
