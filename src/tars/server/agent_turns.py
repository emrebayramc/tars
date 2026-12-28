"""Thread-safe tracking of in-flight agentic/self-improve runs for /api/health and /api/state.

Each acquired slot gets a unique slot id. Releasing is idempotent: calling
release with the same slot id twice is a no-op. This lets `/api/cancel`
free the slot immediately without double-decrementing when the cancelled
turn eventually finishes its own `finally` block.
"""

from __future__ import annotations

import os
import threading
import uuid

_lock = threading.Lock()
_active_slots: set[str] = set()
# Turns continued after a restart. They do not use up the limit: someone who
# reopens TARS can send a message while interrupted chats finish.
_resumed_slots: set[str] = set()


def max_concurrent_agent_turns() -> int:
    return max(1, int(os.environ.get("TARS_MAX_CONCURRENT_TURNS", "4")))


def format_server_busy_message(active_turns: int, max_turns: int | None = None) -> str:
    maximum = max_concurrent_agent_turns() if max_turns is None else max_turns
    return (
        f"Server busy: {active_turns}/{maximum} concurrent turn(s) already running. "
        "Try again in a moment."
    )


def resumed_agent_turn_begin() -> str:
    """Track a turn that continues after a restart. Returns the slot id."""
    slot = uuid.uuid4().hex
    with _lock:
        _resumed_slots.add(slot)
    return slot


def try_active_agent_turn_begin() -> str | None:
    """Acquire a slot only if below the concurrency limit. Returns slot id or None."""
    slot = uuid.uuid4().hex
    with _lock:
        if len(_active_slots) >= max_concurrent_agent_turns():
            return None
        _active_slots.add(slot)
        return slot


def active_agent_turn_end(slot: str | None) -> None:
    """Release a slot. Idempotent: no-op if slot was already released."""
    if not slot:
        return
    with _lock:
        _active_slots.discard(slot)
        _resumed_slots.discard(slot)


def release_session_slots(slot_ids: list[str] | None) -> int:
    """Release multiple slots at once. Returns count of slots actually released."""
    if not slot_ids:
        return 0
    released = 0
    with _lock:
        for slots in (_active_slots, _resumed_slots):
            ended = slots.intersection(slot_ids)
            slots -= ended
            released += len(ended)
    return released


def snapshot_active_agent_turns() -> int:
    with _lock:
        return len(_active_slots) + len(_resumed_slots)
