"""Classify remote-wait cancellation without replaying pending calls."""

from __future__ import annotations

import logging
from typing import Any

from tars.server.remote_tool_inbox import remote_tool_dispatch_allowed
from tars.server.restart_resume_recovery import suspend_remote_tool_resume

_log = logging.getLogger("tars.server.session_recovery")


def handle_cancelled_resume(
    state: dict[str, Any], sid: str, resumed_turn: tuple[Any, Any],
) -> bool:
    """Handle supersession or keep a live batch available for its callback."""
    if (state.get("_session_deleted")
            or (state.get("_current_turn_id"), state.get("_turn_token")) != resumed_turn):
        _log.info("resume: sid=%s result wait cancelled after turn ownership changed", sid)
        return True
    if (state.get("_turn_in_flight")
            and state.get("_tool_calls_pending")
            and remote_tool_dispatch_allowed(state)):
        _log.warning(
            "resume: sid=%s result waiter cancelled with the original batch still pending",
            sid,
        )
        suspend_remote_tool_resume(
            state,
            detail="Remote result waiter cancelled; awaiting the original tool callback.",
        )
        return True
    return False


def drop_unconsumed_resume_batches(state: dict[str, Any]) -> None:
    """Do not re-dispatch side-effecting calls after their waiter exits."""
    pending = state.pop("_tool_calls_pending", None)
    if isinstance(pending, list) and pending:
        _log.info(
            "resume: abandoning %d unconsumed pending batch(es) so /watch cannot re-dispatch them",
            len(pending),
        )
