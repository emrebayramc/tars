"""Reconcile in-flight sessions after a backend restart.

The Problem
-----------
TARS session state (`ctx.sessions`) and the per-turn `_tool_result_queue`
live in-memory on the worker process. When the container dies mid-turn
(rollover, OOM, crash, ACA workload-profile change, etc.), the queue is
gone and the in-flight worker thread is killed. The session JSON on disk
still has `_turn_in_flight=True` because the persisted snapshot was taken
just before the kill, but no worker is driving it anymore. The IDE's
subsequent `POST /api/tool-results` lands in the new container, finds no
queue, and silently drops the result (see `routes_runtime` /api/tool-results
handler logging "tool-results arrived after queue teardown").

Two failure modes converge in the same symptom:

1. The turn was waiting on a remote tool call (e.g. a 10-minute
   `npm run test:sentinel:smoke`). The IDE is still running it. When it
   finishes, the IDE POSTs to the new backend — which discards the result
   because no worker is waiting. The turn appears stuck forever.
2. The turn was mid-LLM-call (between tool batches). There's nothing for
   the IDE to deliver; the model never sent more output.

The Fix
-------
At backend startup, scan every persisted session under `<working_dir>/
<TARS_UI_SESSIONS_DIR>` and classify each:

- **Resumable via tool result** (`_turn_in_flight=True` AND
  `_tool_calls_pending` non-empty): spawn a worker thread that re-creates
  the call-ID result broker, restores the pending batch, waits for the IDE's POST
  through the broker, records the result into the persisted chain, and continues
  the agentic loop via `tars.agentic.turn.turn_loop.run_agentic_turn` with the
  `_restart_resume_mode` flag (skips the chain-wipe at the top of the loop).
  If no executor claims a batch before the receipt deadline, retain it without
  a worker and resume only after the complete batch reaches the durable inbox.
- **Resumable via model call** (`_turn_in_flight=True`, no pending tool calls,
  but the original user text and turn id are on disk): a dead model call had
  no side effects, and a local tool that was cut off is recorded with an unknown
  outcome, so a worker re-enters the same turn and asks the model for the next
  step against the rehydrated chain. Case 2 above used to be treated
  as fatal, which forced the user to type "continue" — and that fresh turn
  inherits the dead turn's evidence as its oldest entries, so the replay budget
  demotes all of it to stubs and the model re-does work it cannot see. Bounded
  by `TARS_MAX_RESTART_RESUME_ATTEMPTS` so a turn whose prompt reliably kills
  the container cannot ride the restart loop forever. Client-owned model
  credentials defer this worker until the authenticated IDE reconnects.
- **Unresumable** (`_turn_in_flight=True` with nothing to resume from, or the
  attempt budget is spent): mark the open turn `interrupted` with a clear
  assistant message about the restart, clear `_turn_in_flight`, persist. The
  user reconnects and sees the failure instead of staring at a frozen widget.

This file is intentionally small. The complicated bits (waiting on the
queue, walking the chain, deciding next LLM call) all live in
`tars.agentic.turn.turn_loop` and `tars.agentic.turn.restart_resume`. This module enumerates, classifies, and
spawns the right kind of follow-up work.

Covered by the checkpoint, remote-dispatch, and recovery integration suites.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from tars.runtime_context import turn_resources
from tars.server.chat_state import _now_utc
from tars.server.remote_tool_inbox import (
    RemoteToolWaitCancelledError,
    clear_result_broker,
    publish_recovered_inbox_results,
    restore_recovery_result_broker,
)
from tars.server.restart_resume_policy import (
    can_resume_model_call,
    max_restart_resume_attempts,
    resume_attempts_for_current_turn,
)
from tars.server.restart_resume_recovery import (
    capture_restart_resume_failure,
    remote_tool_resume_suspended,
    resume_suspended_remote_turn,
    suspend_remote_tool_resume,
    suspended_remote_tool_wait_ready,
)
from tars.server.server_context import (
    ServerContext,
    attach_session_checkpoint,
    mark_startup_session_ready,
    signal_session_update,
)
from tars.server.session_resume_outcome import (
    drop_unconsumed_resume_batches,
    handle_cancelled_resume,
)
from tars.server.session_store import (
    bind_session_persistence,
    session_save_lock,
)
from tars.server.session_store import (
    load_session as _load_session,
)
from tars.server.session_store import (
    save_session as _save_session,
)
from tars.server.session_store_helpers import sessions_dir as _sessions_dir
from tars.server.turn_journal import interrupt_open_turns

_log = logging.getLogger("tars.server.session_recovery")


_RESUME_FAILED_MESSAGE = (
    "Server restarted before this turn produced a response. "
    "Resend the same message to retry."
)

_RESUME_MODE_TOOL_RESULT = "tool_result"
_RESUME_MODE_MODEL_CALL = "model_call"
_RESUME_MODE_ADMITTED_OBJECTIVE = "admitted_objective"


def reconcile_persisted_sessions(
    ctx: ServerContext,
    *,
    signal_loop: asyncio.AbstractEventLoop | None = None,
) -> dict[str, int]:
    """Walk every persisted session on disk and reconcile turn_in_flight state.

    `signal_loop` is the asyncio loop running the FastAPI lifespan — captured
    by `schedule_startup_reconcile` in the main thread because resume workers
    run on background threads that don't have a default loop. None disables
    SSE signalling for resumed turns (used in tests).

    Returns resumed/failed/skipped counters. A corrupt session is isolated;
    an unavailable durable-journal scan raises and blocks objective execution.
    """
    from tars.server.approval_admission_recovery import restore_unstarted_approval
    from tars.server.objective_recovery import discover_objective_sessions
    from tars.server.objective_recovery_route import (
        interrupt_recovery_admission,
        pending_recovery_admission,
    )
    from tars.server.session_deletion import recover_pending_session_deletions

    counts = {"resumed": 0, "failed": 0, "skipped": 0}
    counts["failed"] += recover_pending_session_deletions(ctx)
    objective_sessions = discover_objective_sessions(ctx)
    folder = _sessions_dir(working_dir=ctx.working_dir)
    persisted_paths = {}
    modified_times = {}
    for path in folder.glob("*.json"):
        try:
            modified_times[path.stem] = path.stat().st_mtime
        except FileNotFoundError:
            _log.info("reconcile: session disappeared before scan: %s", path.stem)
            continue
        persisted_paths[path.stem] = path
    persisted_ids = set(persisted_paths)
    session_ids = sorted(
        persisted_ids | objective_sessions,
        key=lambda sid: modified_times.get(sid, 0),
        reverse=True,
    )

    for sid in session_ids:
        if sid not in persisted_ids:
            _log.error("objective recovery blocked: orphaned journal sid=%s", sid)
            counts["failed"] += 1
            mark_startup_session_ready(ctx, sid)
            continue
        try:
            with session_save_lock(sid):
                state = ctx.sessions.get(sid)
                if state is None:
                    state = _load_session(working_dir=ctx.working_dir, session_id=sid)
                    restore_unstarted_approval(state)
                    ctx.sessions[sid] = state
                    ctx.locks.setdefault(sid, asyncio.Lock())
                    bind_session_persistence(
                        state, lambda sid=sid, state=state: ctx.sessions.get(sid) is state,
                    )
        except (OSError, RuntimeError, ValueError) as exc:
            _log.warning("reconcile: could not load %s: %s", sid, exc)
            counts["skipped"] += 1
            mark_startup_session_ready(ctx, sid)
            continue
        if pending_recovery_admission(state) is not None:
            state["_objective_recovery_pending"] = True
            if sid in objective_sessions:
                if _spawn_resume_worker(
                    ctx, sid, state, signal_loop=signal_loop,
                    mode=_RESUME_MODE_ADMITTED_OBJECTIVE,
                ):
                    counts["resumed"] += 1
                else:
                    counts["skipped"] += 1
            else:
                interrupt_recovery_admission(
                    state, reason="Server restarted during objective recovery.",
                )
                _save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
                counts["failed"] += 1
            mark_startup_session_ready(ctx, sid)
            continue
        if not state.get("_turn_in_flight"):
            if signal_loop is not None:
                signal_loop.call_soon_threadsafe(_schedule_pending_title, ctx, sid, state)
            if sid in objective_sessions or state.get("_tool_calls_pending"):
                from tars.server.objective_recovery import reconcile_idle_objective

                state["_objective_recovery_pending"] = True
                try:
                    attach_session_checkpoint(ctx, sid, state)
                    if reconcile_idle_objective(state):
                        counts["resumed"] += 1
                    else:
                        counts["skipped"] += 1
                        _log.warning(
                            "reconcile: idle remote batch retained sid=%s pending_calls=%d",
                            sid, state["_restart_resume_recovery"]["pending_call_count"],
                        )
                        _save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
                except Exception as exc:
                    state["last_exception"] = f"{type(exc).__name__}: {exc}"
                    _log.exception("reconcile: idle objective failed sid=%s", sid)
                    counts["failed"] += 1
            mark_startup_session_ready(ctx, sid)
            continue
        pending = state.get("_tool_calls_pending") or []
        if pending:
            start = resume_suspended_remote_turn if suspended_remote_tool_wait_ready(state) else _spawn_resume_worker
            spawned = start(ctx, sid, state, signal_loop=signal_loop)
            if spawned:
                counts["resumed"] += 1
            else:
                counts["skipped"] += 1
        elif can_resume_model_call(state):
            from tars.server.client_model_recovery import start_model_call_recovery

            if start_model_call_recovery(ctx, sid, state, signal_loop=signal_loop):
                counts["resumed"] += 1
            else:
                counts["skipped"] += 1
        elif sid in objective_sessions:
            if _spawn_resume_worker(
                ctx, sid, state, signal_loop=signal_loop, mode="objective_only",
            ):
                counts["resumed"] += 1
            else:
                counts["skipped"] += 1
        else:
            attempts = resume_attempts_for_current_turn(state)
            reason = ""
            if attempts >= max_restart_resume_attempts():
                reason = (
                    f"Backend restarted mid-turn again after {attempts} automatic "
                    "resume attempt(s); not retrying so a turn that keeps killing "
                    "the container cannot loop across restarts."
                )
            _mark_unresumable_failed(ctx, sid, state, reason=reason)
            counts["failed"] += 1
        mark_startup_session_ready(ctx, sid)

    if counts["resumed"] or counts["failed"]:
        _log.info(
            "reconcile_persisted_sessions: resumed=%d failed=%d skipped=%d",
            counts["resumed"], counts["failed"], counts["skipped"],
        )
    return counts


def _mark_unresumable_failed(
    ctx: ServerContext, sid: str, state: dict[str, Any], *, reason: str = ""
) -> None:
    """Heal a session that cannot be auto-resumed.

    Uses the same `interrupt_open_turns` mechanism that `heal_session_state`
    triggers on session re-open, but does it proactively at startup so the
    dashboard doesn't show `turn_active=True` for a dead worker until the
    user happens to reload the session.
    """
    healed = interrupt_open_turns(
        state,
        updated_at=_now_utc(),
        reason=reason or (
            "Backend restarted mid-turn with nothing on disk to resume the turn from."
        ),
        assistant_text=_RESUME_FAILED_MESSAGE,
    )
    state["_turn_in_flight"] = False
    state.pop("_tool_calls_pending", None)
    state.pop("_pending_user_text", None)
    state.pop("_turn_token", None)
    _save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
    _log.info(
        "reconcile: marked sid=%s as failed (no pending tool call to resume; healed=%s)",
        sid, healed,
    )


def _schedule_pending_title(ctx: ServerContext, sid: str, state: dict[str, Any]) -> None:
    """Request the title that a finished chat still needs. Runs on the server's event loop."""
    from tars.server.server_support import _schedule_title_generation

    if not state.get("_title_pending"):
        return
    _schedule_title_generation(
        loop=asyncio.get_running_loop(),
        lock=ctx.locks[sid],
        working_dir=ctx.working_dir,
        session_id=sid,
        state=state,
        on_update=lambda: signal_session_update(ctx, sid),
    )


async def _run_resume_worker_with_lock(
    ctx: ServerContext,
    sid: str,
    state: dict[str, Any],
    mode: str,
) -> None:
    """Run recovery under the same async turn ownership used by chat turns."""
    async with ctx.locks[sid]:
        await asyncio.to_thread(_resume_thread_body, ctx, sid, state, mode)
    resume_suspended_remote_turn(ctx, sid, state, signal_loop=asyncio.get_running_loop())
    if not state.get("_turn_in_flight"):
        _schedule_pending_title(ctx, sid, state)


def _spawn_resume_worker(
    ctx: ServerContext,
    sid: str,
    state: dict[str, Any],
    *,
    signal_loop: asyncio.AbstractEventLoop | None = None,
    mode: str = _RESUME_MODE_TOOL_RESULT,
) -> bool:
    """Spawn a background worker thread that continues the agentic loop from
    where the killed worker left off.

    In `tool_result` mode the worker first waits for the IDE's POST; in
    `model_call` mode there is nothing outstanding and it goes straight back
    into the loop.

    `signal_loop` is the FastAPI lifespan loop. When available, recovery is
    scheduled on that loop and holds the session's async turn lock for its full
    lifetime. If None, the standalone/test fallback uses a background thread
    and SSE signalling becomes a no-op.

    Returns True if a worker was spawned, False if the session is not in
    a state we can resume from (no pending batch, lock already held, etc.).
    """
    pending_batches = state.get("_tool_calls_pending") or []
    if mode == _RESUME_MODE_TOOL_RESULT and not pending_batches:
        return False
    with session_save_lock(sid):
        lock = ctx.locks.get(sid)
        if state.get("_recovery_resume_active") or (lock is not None and lock.locked()):
            _log.info("resume: skip sid=%s (lock already held — race with new request)", sid)
            return False
        live = ctx.sessions.get(sid)
        if state.get("_session_deleted") or (live is not None and live is not state):
            return False
        previous_pending = bool(state.get("_objective_recovery_pending"))
        ctx.sessions[sid] = state
        ctx.locks.setdefault(sid, asyncio.Lock())

        def rollback_setup() -> None:
            state.pop("_recovery_resume_active", None)
            if not previous_pending:
                state.pop("_objective_recovery_pending", None)
            clear_result_broker(state)

        try:
            # A result channel sends the turn's tools to the client. A turn whose tools
            # run in this server must not get one: nobody would answer.
            if pending_batches or state.get("_remote_execution_required"):
                restore_recovery_result_broker(state)
            state["_recovery_resume_active"] = True
            live_parked = state.get("_live_parked_turn") == (state.get("_current_turn_uid"), state.get("_turn_token"))
            if ctx.objective_storage is not None and not live_parked:
                state["_objective_recovery_pending"] = True
            attach_session_checkpoint(ctx, sid, state)
        except BaseException:
            rollback_setup()
            raise

    if mode == _RESUME_MODE_TOOL_RESULT:
        state["_tool_calls_restored_from_disk"] = {
            str(call.get("call_id") or "")
            for batch in pending_batches
            if isinstance(batch, list)
            for call in batch
            if isinstance(call, dict) and call.get("call_id")
        }
    state["_progress_lines"] = []
    state["_streaming_text"] = []
    state["_reasoning_stream_chunks"] = []
    state.setdefault("_file_changes", [])

    if signal_loop is not None:
        def _signal_sse() -> None:
            try:
                signal_loop.call_soon_threadsafe(signal_session_update, ctx, sid)
            except RuntimeError:
                pass
    else:
        def _signal_sse() -> None:
            pass

    turn_resources(state).signal_sse = _signal_sse

    progress_lines = state["_progress_lines"]

    def _append_progress(message: str) -> None:
        if progress_lines and progress_lines[-1] == message:
            return
        progress_lines.append(message)
        _signal_sse()

    turn_resources(state).on_progress = _append_progress

    if signal_loop is not None and signal_loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(
                _run_resume_worker_with_lock(ctx, sid, state, mode),
                signal_loop,
            )
        except RuntimeError:
            rollback_setup()
            _log.exception("resume: could not schedule worker for sid=%s", sid)
            return False
    else:
        thread = threading.Thread(
            target=_resume_thread_body,
            args=(ctx, sid, state, mode),
            daemon=True,
            name=f"tars-resume-{sid[:12]}",
        )
        try:
            thread.start()
        except RuntimeError:
            rollback_setup()
            _log.exception("resume: could not start worker for sid=%s", sid)
            return False
    _log.info(
        "resume: spawned %s worker for sid=%s with %d pending batch(es)",
        mode, sid, len(pending_batches),
    )
    return True


def _resume_thread_body(
    ctx: ServerContext, sid: str, state: dict[str, Any], mode: str = _RESUME_MODE_TOOL_RESULT
) -> None:
    """Continue the selected turn under the recovery worker's session lock."""
    from tars.agentic.tools.remote_tool_bridge import RemoteToolResultsDeadlineExceededError
    from tars.agentic.turn.restart_resume import (
        resume_after_model_call,
        resume_after_remote_tool_dispatch,
    )
    from tars.server.agent_turns import (
        active_agent_turn_end as _end,
    )
    from tars.server.agent_turns import (
        resumed_agent_turn_begin as _begin,
    )

    slot = _begin()
    state.setdefault("_active_turn_slots", []).append(slot)
    objective_blocked = False
    resumed_turn = (state.get("_current_turn_id"), state.get("_turn_token"))
    try:
        from tars.server.objective_recovery import resume_objective_session

        try:
            live_parked = state.pop("_live_parked_turn", None)
            if (mode != _RESUME_MODE_TOOL_RESULT or state.get("_objective_recovery_pending")
                    or live_parked != (state.get("_current_turn_uid"), state.get("_turn_token"))):
                resume_objective_session(
                    state, resolve_pending=mode != _RESUME_MODE_ADMITTED_OBJECTIVE,
                )
        except Exception:
            objective_blocked = ctx.objective_storage is not None
            raise
        if mode == _RESUME_MODE_ADMITTED_OBJECTIVE:
            return
        # Callback commits hold this lock while deciding whether delivery is deferred.
        with session_save_lock(sid):
            state.pop("_objective_recovery_pending", None)
            if mode == _RESUME_MODE_TOOL_RESULT:
                publish_recovered_inbox_results(state)
        if mode == "objective_only":
            return
        try:
            if mode == _RESUME_MODE_MODEL_CALL:
                resume_after_model_call(state)
            else:
                resume_after_remote_tool_dispatch(state)
        except RemoteToolResultsDeadlineExceededError as timeout:
            if timeout.classification == "no_execution_receipt" and timeout.partial_results:
                from tars.agentic.tools.remote_tool_recovery import record_recovered_tool_results
                from tars.turn_steering import steering_lock

                with steering_lock(state):
                    if (state.get("_current_turn_id"), state.get("_turn_token")) != resumed_turn:
                        return
                    record_recovered_tool_results(state, timeout.partial_results, state.get("_pending_user_text") or "")
            raise
    except Exception as exc:
        cancellation_handled = (
            isinstance(exc, RemoteToolWaitCancelledError)
            and not objective_blocked
            and handle_cancelled_resume(state, sid, resumed_turn)
        )
        if (isinstance(exc, RemoteToolResultsDeadlineExceededError)
                and exc.classification == "no_execution_receipt" and not objective_blocked):
            from tars.turn_steering import steering_lock

            with steering_lock(state):
                if (state.get("_current_turn_id"), state.get("_turn_token")) != resumed_turn:
                    return
                _log.info("resume: sid=%s awaiting IDE results for unclaimed batch", sid)
                suspend_remote_tool_resume(state, detail=str(exc))
        elif not cancellation_handled:
            _log.exception("resume: worker thread crashed for sid=%s", sid)
            detail = f"{type(exc).__name__}: {exc}".strip()
            state["last_exception"] = detail
            capture_restart_resume_failure(state, detail=detail)
            if not objective_blocked:
                interrupt_open_turns(
                    state,
                    updated_at=_now_utc(),
                    reason=f"restart_resume_failed: {detail}",
                    assistant_text=f"ERROR: backend restart-resume failed: {detail}.",
                )
            state["_error_logged_to_history"] = True
    finally:
        if mode == _RESUME_MODE_ADMITTED_OBJECTIVE:
            from tars.server.objective_recovery_route import interrupt_recovery_admission

            interrupt_recovery_admission(
                state, reason="Server restarted during objective recovery.",
            )
        from tars.server.client_model_recovery import client_model_resume_suspended

        remote_suspended = remote_tool_resume_suspended(state)
        suspended = remote_suspended or client_model_resume_suspended(state)
        if not objective_blocked and not suspended:
            drop_unconsumed_resume_batches(state)
        clear_result_broker(state)
        state.pop("_tool_calls_restored_from_disk", None)
        turn_resources(state).signal_sse = None
        turn_resources(state).on_progress = None
        if not suspended:
            turn_resources(state).qwen_connection = None
        if not objective_blocked and not suspended:
            state["_turn_in_flight"] = False
            state["_title_pending"] = not state.get("title_generated")
            state.pop("_pending_user_text", None)
            if (state.get("_restart_resume_recovery") or {}).get("status") in {
                "resuming", "waiting_for_tool_results",
            }:
                state.pop("_restart_resume_recovery", None)
        state.pop("_recovery_resume_active", None)
        _save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
        signal_session_update(ctx, sid)
        _end(slot)
        slots = state.get("_active_turn_slots")
        if isinstance(slots, list):
            try:
                slots.remove(slot)
            except ValueError:
                pass


def schedule_startup_reconcile(ctx: ServerContext) -> None:
    """Run `reconcile_persisted_sessions` in a background thread at startup.

    Done off the main thread so a slow scan (lots of sessions) can't delay
    the FastAPI lifespan from completing — the backend should accept
    `/api/health` requests immediately even while reconcile is still
    classifying sessions. Each resume worker is itself a background thread,
    so the scan just spawns and returns.

    Captures the asyncio event loop here (in the main thread where the
    FastAPI lifespan is running) and passes it down so resume workers can
    schedule `signal_session_update` cross-thread. Background threads
    can't safely call `asyncio.get_event_loop()` in Python 3.10+.
    """
    try:
        signal_loop = asyncio.get_running_loop()
    except RuntimeError:
        signal_loop = None

    with ctx.startup_reconcile_condition:
        ctx.startup_reconciled_ids.clear()
        ctx.startup_reconcile_complete.clear()

    def _runner() -> None:
        try:
            reconcile_persisted_sessions(ctx, signal_loop=signal_loop)
        except Exception:
            _log.exception("reconcile: top-level scan crashed; backend continues serving")
        finally:
            with ctx.startup_reconcile_condition:
                ctx.startup_reconcile_complete.set()
                ctx.startup_reconcile_condition.notify_all()

    threading.Thread(
        target=_runner,
        daemon=True,
        name="tars-startup-reconcile",
    ).start()
