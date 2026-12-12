"""Background turn lifecycle decoupled from SSE subscriber connections."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any

from tars.runtime_context import turn_resources
from tars.server.agent_turns import active_agent_turn_end
from tars.server.async_session_io import persist_session
from tars.server.chat_state import _append_assistant
from tars.server.restart_resume_recovery import remote_tool_resume_suspended, resume_suspended_remote_turn
from tars.server.server_support import _run_turn, _schedule_title_generation
from tars.server.session_store import save_session as _save_session
from tars.server.stream_state import _cleanup_chat_stream_state
from tars.server.stream_terminal import assistant_exception_text
from tars.server.turn_admission import release_turn_lock
from tars.server.turn_cancellation import wait_for_cancellation_commit
from tars.server.turn_journal import has_terminal_assistant_message
from tars.turn_steering import steering_lock

_log = logging.getLogger("tars.server")


class TurnDeadlineExceededError(TimeoutError):
    """An explicitly configured server turn deadline expired."""


@dataclass(frozen=True)
class TimedTurnOutcome:
    finished_at: float
    error: Exception | None = None


def run_timed_turn(run: Callable[[], None]) -> TimedTurnOutcome:
    try:
        run()
    except Exception as exc:
        return TimedTurnOutcome(monotonic(), exc)
    return TimedTurnOutcome(monotonic())


async def await_turn_result(
    worker: concurrent.futures.Future[TimedTurnOutcome], deadline_at: float | None,
) -> None:
    future = asyncio.wrap_future(worker)
    if deadline_at is None:
        outcome = await asyncio.shield(future)
    else:
        await asyncio.wait((future,), timeout=max(0, deadline_at - monotonic()))
        # The producer can finish before the event loop receives the handoff.
        if not worker.done():
            raise TurnDeadlineExceededError("Configured turn deadline exceeded")
        outcome = worker.result()
        if outcome.finished_at > deadline_at:
            raise TurnDeadlineExceededError("Configured turn deadline exceeded") from outcome.error
    if outcome.error is not None:
        raise outcome.error


def _run_finalizer_step(session_id: str, step: str, action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        _log.exception("session turn finalizer failed during %s for %s", step, session_id)


async def _persist_final_session(working_dir: str, session_id: str, state: dict[str, Any]) -> None:
    if not await persist_session(_save_session, working_dir, session_id, state):
        reason = state.get("_last_session_save_error") or "snapshot was not committed"
        raise RuntimeError(f"Session {session_id} final save failed: {reason}")


async def _finalize_turn_completion(
    *,
    session_id: str,
    state: dict[str, Any],
    lock: asyncio.Lock,
    working_dir: str,
    on_update: Callable[[], None],
    executor: concurrent.futures.ThreadPoolExecutor,
    owns_turn: Callable[[], bool],
    turn_id: int | None,
) -> str | None:
    """Run every completion step without allowing cleanup failures to strand the lock."""
    def cleanup_owned_turn() -> bool:
        with steering_lock(state):
            if not owns_turn():
                return False
            _run_finalizer_step(
                session_id,
                "stream cleanup",
                lambda: _cleanup_chat_stream_state(state, turn_finished=not remote_tool_resume_suspended(state)),
            )
            return True

    try:
        if not await asyncio.to_thread(cleanup_owned_turn):
            return await wait_for_cancellation_commit(state, turn_id)
        try:
            await _persist_final_session(working_dir, session_id, state)
        except Exception:
            _log.warning("retrying failed final session save for %s", session_id, exc_info=True)
            try:
                await _persist_final_session(working_dir, session_id, state)
            except Exception as exc:
                _log.exception("session turn finalizer failed during session save for %s", session_id)
                error = assistant_exception_text(exc)
                state["_terminal_persistence_error"] = error
                state["last_exception"] = error
                return error
        finally:
            state.pop("_turn_completion_pending", None)
        return None
    finally:
        _run_finalizer_step(session_id, "session update", on_update)
        _run_finalizer_step(
            session_id,
            "lock release",
            lambda: release_turn_lock(lock, state) if lock.locked() else None,
        )
        _run_finalizer_step(session_id, "executor shutdown", lambda: executor.shutdown(wait=False))


def submit_turn_job(
    executor: concurrent.futures.ThreadPoolExecutor,
    *,
    state: dict[str, Any],
    user_text: str,
    slot: str,
    expected_turn: tuple[str, str],
) -> concurrent.futures.Future[None]:
    future = executor.submit(
        _run_turn, state, user_text, slot, expected_turn=expected_turn, allow_executor_reconnect=True,
    )
    # An invalidated worker can return before registering this slot in the session.
    future.add_done_callback(lambda _: active_agent_turn_end(slot))
    return future


async def run_turn_completion(
    future: concurrent.futures.Future[None],
    *,
    ctx: Any,
    session_id: str,
    state: dict[str, Any],
    lock: asyncio.Lock,
    working_dir: str,
    turn_id: int | None,
    turn_token: str,
    on_update: Callable[[], None],
    executor: concurrent.futures.ThreadPoolExecutor,
) -> str | None:
    resources = turn_resources(state)
    qwen_connection = resources.qwen_connection

    def owns_turn() -> bool:
        return (state.get("_current_turn_id") == turn_id
                and state.get("_turn_token") == turn_token)

    def append_failure(exc: Exception) -> bool:
        with steering_lock(state):
            if not owns_turn() or (
                turn_id is not None and has_terminal_assistant_message(state, turn_id)
            ):
                return False
            state["assistant_text"] = assistant_exception_text(exc)
            _append_assistant(state)
            return True

    worker_error = None
    try:
        try:
            await asyncio.wrap_future(future)
        except Exception as exc:
            _log.exception("session turn failed while completing stream for %s", session_id)
            if await asyncio.to_thread(append_failure, exc):
                worker_error = str(exc) or type(exc).__name__
        else:
            if owns_turn():
                _schedule_title_generation(
                    loop=asyncio.get_event_loop(),
                    lock=lock,
                    working_dir=working_dir,
                    session_id=session_id,
                    state=state,
                    on_update=on_update,
                )
    finally:
        suspended = owns_turn() and remote_tool_resume_suspended(state)
        persistence_error = await _finalize_turn_completion(
            session_id=session_id,
            state=state,
            lock=lock,
            working_dir=working_dir,
            on_update=on_update,
            executor=executor,
            owns_turn=owns_turn,
            turn_id=turn_id,
        )
        if suspended and not persistence_error and owns_turn():
            # Results can arrive between suspension and release of the original turn lock.
            resume_suspended_remote_turn(ctx, session_id, state, signal_loop=asyncio.get_running_loop())
        elif resources.qwen_connection is qwen_connection:
            resources.qwen_connection = None
    return persistence_error or worker_error
