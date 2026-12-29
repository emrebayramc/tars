"""Keep message startup visible without starting tools before its durable save."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from functools import partial

from fastapi.responses import JSONResponse

from tars.chat_modes import mode_label
from tars.logging_context import bind_logging_context
from tars.runtime_context import turn_resources
from tars.server.async_session_io import persist_session
from tars.server.objective_recovery_route import persist_chat_admission
from tars.server.server_context import attach_session_checkpoint, signal_session_update
from tars.server.session_event_log import get_or_create_event_log
from tars.server.stream_state import _configure_remote_tool_execution
from tars.server.stream_terminal import (
    assistant_exception_text,
    last_assistant_terminal_payload,
    terminal_error_event,
)
from tars.server.turn_admission import PendingChatAdmission, pending_chat_admission
from tars.server.turn_cancellation import current_cancellation_commit
from tars.server.turn_journal import has_terminal_assistant_message
from tars.turn_steering import steering_lock

_log = logging.getLogger("tars.server")
_startups: set[asyncio.Task] = set()


def start_chat_admission(
    admission, *, ctx, state, session_id, working_dir, user_id, expected_turn,
    staged, connection, request, message_id, origin_id, sse_wake,
):
    owner = admission.transfer()
    live = staged.live if staged is not None else state
    pending = PendingChatAdmission(expected_turn)
    live["_chat_admission_pending"] = pending

    async def start():
        started = time.monotonic()
        with bind_logging_context(session_id=session_id, turn_id=state.get("_current_turn_id")):
            try:
                error = await persist_chat_admission(
                    state, working_dir=working_dir, session_id=session_id,
                    expected_turn=expected_turn, staged=staged,
                    message_id=message_id, origin_id=origin_id,
                )
                if pending.cancelled:
                    with steering_lock(live):
                        cancellation = current_cancellation_commit(live)
                    if cancellation is None:
                        raise RuntimeError("Cancellation persistence was not confirmed.")
                    cancellation_error = await asyncio.shield(cancellation.saved)
                    if cancellation_error is not None:
                        raise RuntimeError(cancellation_error)
                    return JSONResponse({
                        "error": "admission_cancelled",
                        "message": "You stopped TARS before it finished.",
                    }, status_code=409)
                if error is not None:
                    signal_session_update(ctx, session_id)
                    return error
                if (live.get("_current_turn_uid"), live.get("_turn_token")) != expected_turn:
                    return JSONResponse(
                        {"error": "turn changed before execution"}, status_code=409,
                    )
                if staged is not None:
                    from tars.server.client_model_recovery import bind_client_model_connection

                    bind_client_model_connection(live, connection)
                attach_session_checkpoint(ctx, session_id, live)
                active_mode = (
                    live.get("_mode_picker") if live.get("_auto_mode_resolution_pending")
                    else live.get("_mode", "execute")
                )
                live["_progress_lines"] = [f"{mode_label(active_mode)} mode: Starting request..."]
                live["_file_changes"] = []
                live["_reasoning_stream_chunks"] = []
                live["_commentary_events"] = []
                _configure_remote_tool_execution(live, request)
                get_or_create_event_log(ctx, session_id).clear()
                loop = asyncio.get_running_loop()
                resources = turn_resources(live)
                resources.sse_wake = sse_wake
                resources.sse_loop = loop
                resources.signal_sse = lambda: loop.call_soon_threadsafe(sse_wake.set)
                progress_lines = live["_progress_lines"]

                def progress(text):
                    if not progress_lines or progress_lines[-1] != text:
                        progress_lines.append(text)
                        resources.signal_sse()

                resources.on_progress = progress
                signal_session_update(ctx, session_id)
                return owner.launch(
                    ctx=ctx, session_id=session_id, state=live, working_dir=working_dir,
                    on_update=partial(signal_session_update, ctx, session_id),
                    expected_turn=expected_turn,
                )
            except Exception as exc:
                _log.exception("chat admission failed after %.1fs", time.monotonic() - started)
                from tars.server.session_store import save_session
                from tars.server.stream_state import _record_interrupted_turn

                interrupted = False
                with steering_lock(live):
                    if owner.future is None and (
                        live.get("_current_turn_uid"), live.get("_turn_token")
                    ) == expected_turn:
                        text = assistant_exception_text(exc)
                        live["last_exception"] = text
                        live["_turn_in_flight"] = False
                        if not has_terminal_assistant_message(live, live.get("_current_turn_id")):
                            _record_interrupted_turn(
                                live, assistant_text=text, reason="admission_failed",
                            )
                        interrupted = True
                if interrupted:
                    try:
                        saved = await persist_session(
                            partial(save_session, expected_turn=expected_turn),
                            working_dir, session_id, live,
                        )
                        if not saved and (
                            live.get("_current_turn_uid"), live.get("_turn_token")
                        ) == expected_turn:
                            raise RuntimeError("Startup failure could not be saved.")
                        if saved:
                            with steering_lock(live):
                                if (live.get("_current_turn_uid"), live.get("_turn_token")) == expected_turn:
                                    live.pop("_terminal_persistence_error", None)
                    except Exception as save_error:
                        _log.exception("chat admission failure persistence failed")
                        text = f"{assistant_exception_text(exc)}; {assistant_exception_text(save_error)}"
                        with steering_lock(live):
                            if (live.get("_current_turn_uid"), live.get("_turn_token")) == expected_turn:
                                live["_terminal_persistence_error"] = text
                                live["last_exception"] = text
                        signal_session_update(ctx, session_id)
                        raise RuntimeError(text) from save_error
                signal_session_update(ctx, session_id)
                raise
            finally:
                _log.info("chat admission finished elapsed_ms=%.1f", (time.monotonic() - started) * 1000)
                try:
                    await owner.release()
                finally:
                    if live.get("_chat_admission_pending") is pending:
                        live.pop("_chat_admission_pending")
                    signal_session_update(ctx, session_id)

    task = asyncio.create_task(start())
    _startups.add(task)

    def settled(completed):
        _startups.discard(completed)
        if not completed.cancelled():
            error = completed.exception()
            if error is not None:
                _log.error(
                    "chat startup task failed sid=%s turn_uid=%s",
                    session_id, expected_turn[0],
                    exc_info=(type(error), error, error.__traceback__),
                )

    task.add_done_callback(settled)
    return task


async def admission_progress(startup, session_id, state):
    started = time.monotonic()
    while not startup.done():
        elapsed = int(time.monotonic() - started)
        pending = pending_chat_admission(state)
        yield {
            "event": "admission_progress",
            "data": json.dumps({
                "session_id": session_id,
                "text": f"{pending.progress_text()} ({elapsed}s)" if pending is not None else "Starting request...",
            }),
        }
        await asyncio.wait((startup,), timeout=10)


def admission_error_event(result, *, session_id, turn_uid, message_id):
    payload = json.loads(result.body)
    return {
        "event": "done",
        "data": json.dumps({
            **payload, "session_id": session_id, "request_id": turn_uid,
            "text": payload.get("message") or payload.get("detail") or payload.get("error"),
            "rejected_queued_message_id": message_id,
        }),
    }


def admission_exception_event(exc, state, *, session_id, turn_id, turn_uid):
    if not state.get("_terminal_persistence_error"):
        payload = last_assistant_terminal_payload(
            state=state, session_id=session_id, sessions=[], turn_id=turn_id,
        )
        if payload is not None and payload.get("turn_uid") == turn_uid:
            return {"event": "done", "data": json.dumps(payload)}
    return terminal_error_event(
        {"_current_turn_uid": turn_uid},
        f"Message startup failed: {type(exc).__name__}: {exc}",
    )
