"""Bound retries when a backend restart interrupts a model call."""

from __future__ import annotations

import os
from typing import Any

from tars.server.turn_journal import has_terminal_assistant_message


def max_restart_resume_attempts() -> int:
    raw = (os.environ.get("TARS_MAX_RESTART_RESUME_ATTEMPTS") or "").strip()
    if raw.isdigit():
        return int(raw)
    return 2


def resume_attempts_for_current_turn(state: dict[str, Any]) -> int:
    record = state.get("_restart_resume_attempts")
    if not isinstance(record, dict) or record.get("turn_id") != state.get("_current_turn_id"):
        return 0
    count = record.get("count")
    return count if isinstance(count, int) and count > 0 else 0


def can_resume_model_call(state: dict[str, Any]) -> bool:
    turn_id = state.get("_current_turn_id")
    return (
        isinstance(turn_id, int)
        and bool(str(state.get("_pending_user_text") or "").strip())
        and not has_terminal_assistant_message(state, turn_id)
        and resume_attempts_for_current_turn(state) < max_restart_resume_attempts()
    )
