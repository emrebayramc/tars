"""Share a cancellation's persistence outcome with the turn's completion."""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from tars.approved_plan import revoke_approved_plan

CANCELLATION_COMMIT = "_cancellation_commit"
_Result = TypeVar("_Result")
_pending_cancellations: set[asyncio.Task] = set()
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CancellationCommit:
    turn_id: int
    turn_uid: str | None
    saved: asyncio.Future[str | None]
    drained: asyncio.Event

    def __deepcopy__(self, memo: dict[int, Any]) -> CancellationCommit:
        # Copies do not own or settle the original turn's runtime future.
        return self


def revoke_interrupted_execution(state: dict) -> tuple[object, object]:
    """Invalidate the worker and its grants under the caller's turn lock."""
    from tars.agentic.integrations.local_browser_session import revoke_extension_share

    scope = (state.get("_current_turn_id"), state.get("_turn_token"))
    state["_turn_token"] = str(uuid.uuid4())
    revoke_extension_share(str(state.get("session_id") or state.get("id") or ""))
    revoke_approved_plan(state)
    state["_turn_in_flight"] = False
    for key in (
        "_progress_lines", "_streaming_text", "_reasoning_stream_chunks",
        "_commentary_events", "_pending_user_text", "pending_tool", "_pending_batch", "_pending_plan",
        "_approved_pending_batch", "_tool_calls_pending", "_session_checkpoint",
    ):
        state.pop(key, None)
    recovery = state.get("_restart_resume_recovery")
    if isinstance(recovery, dict) and recovery.get("turn_id") == scope[0]:
        state.pop("_restart_resume_recovery", None)
    return scope


def stop_interrupted_work(state: dict, scope: tuple[object, object]) -> tuple[list[dict], list[str]]:
    """Attempt cleanup after terminal publication; report each incomplete step."""
    from tars.agentic.model.active_model_state import clear_active_model_state
    from tars.agentic.subagents.background_delivery import cancel_running_background
    from tars.execution_approval import clear_approval
    from tars.local_processes import cancel_local_processes
    from tars.server.client_model_recovery import release_client_model_connection
    from tars.server.remote_tool_inbox import cancel_result_broker

    errors = []
    for label, clean in (
        ("Tool approval", clear_approval),
        ("Remote tool waiter", cancel_result_broker),
        ("Client model connection", release_client_model_connection),
        ("Active model", clear_active_model_state),
        # The terminal snapshot includes these receipts; no separate journal I/O is needed here.
        ("Background work", lambda target: cancel_running_background(
            target, scope=scope, checkpoint_receipts=False,
        )),
    ):
        try:
            clean(state)
        except Exception as exc:
            _log.exception("Interrupted turn cleanup failed: %s", label)
            errors.append(f"{label} cleanup was not confirmed ({type(exc).__name__}).")
    try:
        processes = cancel_local_processes(state, scope[1], wait_seconds=0)
    except Exception as exc:
        _log.exception("Interrupted turn local process cleanup failed")
        errors.append(f"Local process cleanup was not confirmed ({type(exc).__name__}).")
        processes = []
    return processes, errors


def current_cancellation_commit(state: dict, turn_id: int | None = None) -> CancellationCommit | None:
    commit = state.get(CANCELLATION_COMMIT)
    if not isinstance(commit, CancellationCommit) or (
        commit.turn_id != state.get("_current_turn_id") or commit.turn_uid != state.get("_current_turn_uid")
        or (turn_id is not None and turn_id != commit.turn_id)
    ):
        return None
    return commit


def session_is_draining(state: dict, lock: asyncio.Lock | None) -> bool:
    commit = current_cancellation_commit(state)
    return commit is not None and (
        not commit.saved.done()
        or (lock is not None and lock.locked() and not commit.drained.is_set())
    )


def mark_cancellation_drained(state: dict) -> None:
    commit = current_cancellation_commit(state)
    if commit is not None:
        commit.drained.set()


async def wait_for_cancellation_commit(state: dict, turn_id: int | None) -> str | None:
    commit = current_cancellation_commit(state, turn_id)
    return await asyncio.shield(commit.saved) if commit is not None else None


async def wait_for_stream_terminal(
    state: dict, turn_id: int | None, completion: asyncio.Task[str | None],
) -> str | None:
    """Let the subscriber finish after the cancel save, without releasing the worker lock."""
    commit = current_cancellation_commit(state, turn_id)
    return await asyncio.shield(commit.saved if commit is not None else completion)


async def finish_cancellation_in_background(action: Coroutine[Any, Any, _Result]) -> _Result:
    task = asyncio.create_task(action)
    _pending_cancellations.add(task)
    task.add_done_callback(_pending_cancellations.discard)
    return await asyncio.shield(task)
