"""Synchronous JSON turn endpoint used by the text client."""
from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.agentic.model.active_model_state import clear_active_model_state
from tars.runtime_context import turn_resources
from tars.server.agent_turns import (
    active_agent_turn_end,
    format_server_busy_message,
    snapshot_active_agent_turns,
)
from tars.server.async_session_io import persist_session
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import _append_assistant, _apply_user_message, _turn_timeout_seconds
from tars.server.remote_tool_inbox import clear_pending_tool_calls, clear_result_broker
from tars.server.repository_context import (
    apply_repository_context,
    pin_turn_repository,
)
from tars.server.request_workspace import WorkspaceRequestError, validate_request_workspace
from tars.server.server_context import (
    ServerContext,
    attach_session_checkpoint,
    get_or_create_state,
    request_user_id,
    signal_session_update,
)
from tars.server.server_support import _run_turn, _schedule_title_generation
from tars.server.session_store import save_session as _save_session
from tars.server.staged_approval_turn import StagedApprovalTurn
from tars.server.stream_state import _configure_remote_tool_execution, remote_tool_execution_error
from tars.server.stream_terminal import assistant_exception_text, last_assistant_terminal_payload
from tars.server.turn_admission import admit_turn, draining_turn_response
from tars.server.turn_cancellation import (
    CANCELLATION_COMMIT,
    CancellationCommit,
    current_cancellation_commit,
    revoke_interrupted_execution,
    stop_interrupted_work,
)
from tars.server.turn_journal import has_terminal_assistant_message
from tars.turn_steering import steering_lock

_log = logging.getLogger("tars.server")


def _expire_json_turn(
    state: dict, commit: CancellationCommit, expected_turn: tuple[str, str], timeout: int | None,
) -> tuple[str, list[str]] | None:
    with steering_lock(state):
        if (state.get("_current_turn_uid"), state.get("_turn_token")) != expected_turn:
            return None
        if has_terminal_assistant_message(state, commit.turn_id):
            clear_pending_tool_calls(state, discard=True)
            state["_turn_in_flight"] = False
            state.pop("_pending_user_text", None)
            return None
        scope = revoke_interrupted_execution(state)
        state["last_exception"] = f"TimeoutError (>{timeout}s)"
        state["last_agent"] = "timeout"
        message = (
            f"ERROR: TimeoutError (>{timeout}s)\n\n"
            "The explicitly configured server turn deadline expired. "
            "Saved evidence is retained; external work may still be running."
        )
        state["assistant_text"] = message
        _append_assistant(state)
        state[CANCELLATION_COMMIT] = commit
        _, cleanup_errors = stop_interrupted_work(state, scope)
        return message, cleanup_errors


def register_turn_route(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/turn")
    async def api_turn(request: Request) -> JSONResponse:
        from tars.server.client_provider_credentials import qwen_connection
        from tars.server.confirmation import parse_approval_decision

        body = await request.json()
        try:
            connection = qwen_connection(request)
            approval = parse_approval_decision(body.get("approval"))
        except ValueError as exc:
            _log.warning("invalid turn request parameters: %s", exc)
            return JSONResponse({"error": "Invalid request parameters"}, status_code=400)
        user_text = str(body.get("user_text") or "").strip()
        session_id = body.get("session_id")
        try:
            workspace_dir = validate_request_workspace(body.get("workspace_dir")) or ""
        except WorkspaceRequestError as exc:
            return JSONResponse({"error": exc.detail}, status_code=400)
        if not user_text and approval is None:
            raise RuntimeError("Missing user_text")
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        sid, state, is_new = await asyncio.to_thread(
            get_or_create_state, ctx,
            sid=session_id,
            user_id=user_id,
            workspace_dir=workspace_dir or None,
        )
        if state.get("_recovery_resume_active"):
            return JSONResponse({"error": "session recovery in progress"}, status_code=409)
        lock = ctx.locks[sid]
        draining = draining_turn_response(state, lock)
        if draining is not None:
            return draining
        async with admit_turn(lock, state=state, session_id=sid, turn_id=state.get("_current_turn_id")) as admission:
            from tars.execution_approval import (
                bind_approval_transition,
                capture_approval_transition,
            )
            from tars.server.chat_state import approve_pending_plan, pending_plan_approval_error
            from tars.server.client_model_recovery import bind_client_model_connection
            from tars.server.confirmation import approval_command_message, resolve_approval
            from tars.server.turn_jobs import (
                TurnDeadlineExceededError,
                _persist_final_session,
                await_turn_result,
                run_timed_turn,
            )

            source_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
            try:
                approval_kind = resolve_approval(state, approval, user_text, workspace_dir=workspace_dir)
            except ValueError as exc:
                _log.warning("turn approval resolution failed sid=%s: %s", sid, exc)
                return JSONResponse(
                    {"error": "Approval request is invalid for current session state"},
                    status_code=409,
                )
            plan_error = pending_plan_approval_error(state) if approval_kind == "plan" else ""
            if plan_error:
                return JSONResponse({"error": plan_error}, status_code=409)
            transport_error = remote_tool_execution_error(state, request)
            if transport_error:
                return JSONResponse({"error": transport_error}, status_code=409)
            if not admission.reserve():
                return JSONResponse(
                    {
                        "error": "server_busy",
                        "message": format_server_busy_message(snapshot_active_agent_turns()),
                    },
                    status_code=503,
                )
            slot = admission.slot
            turn_timeout = _turn_timeout_seconds()

            def prepare_turn() -> tuple[StagedApprovalTurn | None, dict] | None:
                with steering_lock(state):
                    if ctx.sessions.get(sid) is not state or (
                        state.get("_current_turn_uid"), state.get("_turn_token")
                    ) != source_turn:
                        return None
                    staged = StagedApprovalTurn(state, owner_id=user_id) if approval_kind is not None else None
                    prepared = staged.draft if staged is not None else state
                    if workspace_dir:
                        apply_repository_context(prepared, workspace_dir)
                    if approval_kind in {"plan", "tool"}:
                        prepared["_mode"] = "execute"
                    message = approval_command_message(approval_kind) if approval_kind else user_text
                    pin_turn_repository(prepared)
                    proof = (
                        capture_approval_transition(state, owner_id=user_id, user_text=message)
                        if staged is None else None
                    )
                    _apply_user_message(
                        prepared, message, [], internal=staged is not None, record_event=staged is None,
                    )
                    _configure_remote_tool_execution(prepared, request)
                    prepared["_progress_lines"] = []
                    prepared["_file_changes"] = []
                    prepared["_streaming_text"] = []
                    prepared["_reasoning_stream_chunks"] = []
                    prepared["_turn_token"] = str(uuid.uuid4())
                    if approval_kind == "plan" and not approve_pending_plan(prepared):
                        return None
                    prepared.pop("_terminal_persistence_error", None)
                    prepared["_turn_completion_pending"] = True
                    bind_client_model_connection(prepared, connection)
                    if staged is None:
                        bind_approval_transition(state, proof)
                    return staged, dict(prepared) if staged is None else prepared

            turn_loop = asyncio.get_running_loop()

            async def complete_turn() -> JSONResponse:
                preparation = await asyncio.to_thread(prepare_turn)
                if preparation is None:
                    return JSONResponse(
                        {"error": "session or turn changed before admission"}, status_code=409,
                    )
                staged, prepared = preparation
                turn_id = prepared["_current_turn_id"]
                turn_user_text = prepared["user_text"]
                expected_turn = (prepared["_current_turn_uid"], prepared["_turn_token"])
                progress_lines = prepared["_progress_lines"]
                deadline_at: float | None = None

                def owns_turn() -> bool:
                    return (state.get("_current_turn_uid"), state.get("_turn_token")) == expected_turn

                def execution_revoked() -> bool:
                    deadline = deadline_at
                    return deadline is not None and monotonic() >= deadline and owns_turn()

                def _signal() -> None:
                    turn_loop.call_soon_threadsafe(signal_session_update, ctx, sid)

                def _append_progress(message_value: str) -> None:
                    if not progress_lines or progress_lines[-1] != message_value:
                        progress_lines.append(message_value)
                        _signal()

                save_admission = (
                    staged.save if staged is not None else partial(_save_session, expected_turn=expected_turn)
                )

                def run_with_connection() -> None:
                    with steering_lock(state):
                        if not owns_turn():
                            return
                        attach_session_checkpoint(ctx, sid, state, execution_revoked=execution_revoked)
                        bind_client_model_connection(state, connection)
                        resources = turn_resources(state)
                        resources.signal_sse = _signal
                        resources.on_progress = _append_progress
                    _run_turn(state, turn_user_text, slot=slot, expected_turn=expected_turn)

                def record_turn_failure(full_tb: str, error_text: str, admission_saved: bool) -> bool:
                    from tars.turn import concise_exception

                    with steering_lock(state):
                        if not owns_turn():
                            return False
                        state["last_exception"] = concise_exception(full_tb)
                        already_logged = state.pop("_error_logged_to_history", False)
                        if (not already_logged or not admission_saved) and not (
                            has_terminal_assistant_message(state, turn_id)
                        ):
                            state["assistant_text"] = error_text
                            _append_assistant(state)
                        clear_active_model_state(state)
                        return True

                def terminal_response() -> JSONResponse:
                    payload = last_assistant_terminal_payload(
                        state=state,
                        session_id=sid,
                        sessions=[],
                        turn_id=turn_id if isinstance(turn_id, int) else None,
                    ) or {}
                    last_msg = next((
                        message for message in reversed(state.get("history") or [])
                        if message.get("role") == "assistant" and message.get("turn_id") == turn_id
                    ), {})
                    review_text = (last_msg.get("extras") or {}).get("review_text") or ""
                    terminal_turn = next((
                        turn for turn in reversed(state.get("turns") or [])
                        if turn.get("turn_uid") == expected_turn[0]
                    ), {})
                    result = {
                        "session_id": sid,
                        "assistant_text": str(payload.get("text") or ""),
                        "approval": payload.get("approval"),
                        "turn_uid": payload.get("turn_uid"),
                        "review_text": review_text.strip(),
                        "intent": state.get("last_intent") or "",
                    }
                    failed = terminal_turn.get("status") == "failed"
                    if failed:
                        result["error"] = True
                    response = JSONResponse(result, status_code=500 if failed else 200)
                    if is_new:
                        response.set_cookie("tars_session", sid, httponly=True, samesite="lax")
                    _schedule_title_generation(
                        loop=turn_loop,
                        lock=lock,
                        working_dir=ctx.working_dir,
                        session_id=sid,
                        state=state,
                        on_update=partial(signal_session_update, ctx, sid),
                    )
                    return response

                worker = None
                timeout_commit = None
                admission_saved = False
                persistence_error = None
                try:
                    admission_saved = await persist_session(save_admission, ctx.working_dir, sid, state)
                    if not admission_saved:
                        raise RuntimeError("The admitted turn snapshot was not committed")
                    if staged is not None:
                        staged.record_user(sid)
                    signal_session_update(ctx, sid)
                    with ctx.tracer.start_as_current_span("tars.api.turn"):
                        admission.executor = ThreadPoolExecutor(max_workers=1)
                        deadline_at = monotonic() + turn_timeout if turn_timeout is not None else None
                        worker = admission.executor.submit(run_timed_turn, run_with_connection)
                        admission.future = worker
                        worker.add_done_callback(lambda _: active_agent_turn_end(slot))
                        admission.slot = None
                        await await_turn_result(worker, deadline_at=deadline_at)
                except TurnDeadlineExceededError:
                    if worker is not None:
                        worker.cancel()
                    timeout_commit = CancellationCommit(
                        turn_id, expected_turn[0], turn_loop.create_future(), asyncio.Event(),
                    )
                    timeout_result = await asyncio.to_thread(
                        _expire_json_turn, state, timeout_commit, expected_turn, turn_timeout,
                    )
                    response = terminal_response() if timeout_result is None else JSONResponse(
                        {
                            "session_id": sid,
                            "assistant_text": timeout_result[0],
                            "error": "timeout",
                            "timeout_seconds": turn_timeout,
                            "cleanup_errors": timeout_result[1],
                        },
                        status_code=408,
                    )
                except Exception:
                    from tars.turn import exception_summary

                    full_tb = traceback.format_exc()
                    _log.exception("turn execution failed sid=%s", sid)
                    error_text = (
                        "ERROR: " + exception_summary(full_tb) if admission_saved
                        else "ERROR: The turn could not be saved before execution. No tools ran."
                    )
                    recorded = await asyncio.to_thread(
                        record_turn_failure, full_tb, error_text, admission_saved,
                    )
                    public_error_text = (
                        "ERROR: Turn execution failed." if admission_saved
                        else "ERROR: The turn could not be saved before execution. No tools ran."
                    )
                    response = terminal_response() if admission_saved and not recorded else JSONResponse(
                        {
                            "session_id": sid, "assistant_text": public_error_text,
                            "error": True if admission_saved else "admission_persistence_failed",
                        },
                        status_code=500 if admission_saved else 503,
                    )
                else:
                    response = terminal_response()
                finally:
                    cancellation = current_cancellation_commit(state, turn_id)
                    if cancellation is not None and cancellation is not timeout_commit:
                        persistence_error = await asyncio.shield(cancellation.saved)
                    elif state.get("_current_turn_uid") == expected_turn[0]:
                        state["current_intent"] = ""
                        clear_result_broker(state)
                        state.pop("_tool_calls_pending", None)
                        deadline_at = None
                        turn_resources(state).signal_sse = None
                        turn_resources(state).on_progress = None
                        if turn_resources(state).qwen_connection is connection:
                            turn_resources(state).qwen_connection = None
                        try:
                            await _persist_final_session(ctx.working_dir, sid, state)
                        except Exception as exc:
                            _log.exception("JSON turn final save failed for %s", sid)
                            persistence_error = assistant_exception_text(exc)
                            state["_terminal_persistence_error"] = persistence_error
                            state["last_exception"] = persistence_error
                        finally:
                            state.pop("_turn_completion_pending", None)
                            signal_session_update(ctx, sid)
                            if cancellation is not None:
                                cancellation.saved.set_result(persistence_error)
                if persistence_error is not None and admission_saved:
                    return JSONResponse(
                        {
                            "session_id": sid,
                            "error": "terminal_persistence_failed",
                            "message": "The turn may have run, but the final result was not confirmed saved.",
                        },
                        status_code=503,
                    )
                return response

            return await asyncio.shield(admission.complete_in_background(complete_turn))
