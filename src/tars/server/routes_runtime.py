from __future__ import annotations

import asyncio
import logging
from functools import partial

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.agent_turns import (
    release_session_slots as _release_session_slots,
)
from tars.server.async_session_io import persist_session
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import _request_session_id, _session_id
from tars.server.remote_tool_lease import (
    claim_remote_tool_leases,
    renew_remote_tool_leases,
)
from tars.server.remote_tool_lease_journal import commit_remote_tool_lease_change, lease_turn_allows_execution
from tars.server.remote_tool_result_commit import commit_remote_tool_results
from tars.server.routes_remote_tool_receipt import register_remote_tool_receipt_route
from tars.server.routes_turn import register_turn_route
from tars.server.routes_watch import register_watch_route
from tars.server.server_context import (
    ServerContext,
    request_user_id,
    signal_session_update,
    wait_for_startup_session,
)
from tars.server.session_store import (
    save_session as _save_session,
)
from tars.server.session_store import session_matches_request
from tars.server.stream_state import _record_interrupted_turn
from tars.server.stream_terminal import assistant_exception_text
from tars.server.turn_admission import pending_chat_admission
from tars.server.turn_cancellation import (
    CANCELLATION_COMMIT,
    CancellationCommit,
    current_cancellation_commit,
    finish_cancellation_in_background,
    revoke_interrupted_execution,
    session_is_draining,
    stop_interrupted_work,
)
from tars.server.turn_journal import has_terminal_assistant_message
from tars.turn_steering import steering_lock

_log = logging.getLogger("tars.server")


def register_runtime_routes(app: FastAPI, ctx: ServerContext) -> None:
    register_watch_route(app, ctx)
    register_remote_tool_receipt_route(app, ctx)

    @app.post("/api/tool-execution-leases")
    async def api_tool_execution_leases(request: Request) -> JSONResponse:
        body = await request.json()
        sid = str(body.get("session_id") or "")
        executor_id = str(body.get("executor_id") or "").strip()
        requested_call_ids = body.get("call_ids")
        claim_id = body.get("claim_id")
        turn_id = body.get("turn_id")
        delivery_only = body.get("delivery_only", False)
        if (not executor_id or not isinstance(requested_call_ids, list) or not isinstance(delivery_only, bool)
                or delivery_only and not claim_id
                or claim_id is not None and (not isinstance(claim_id, str) or not 0 < len(claim_id) <= 128
                                             or body.get("supports_result_replay") is not True)):
            return JSONResponse({"ok": False, "error": "invalid lease request"}, status_code=400)
        call_ids = [str(call_id) for call_id in requested_call_ids if str(call_id)]
        await asyncio.to_thread(wait_for_startup_session, ctx, sid)
        state = ctx.sessions.get(sid)
        if state is None:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        if not session_matches_request(state, user_id=user_id):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        turn_id_value = turn_id if isinstance(turn_id, int) else None
        expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        lease_change = await asyncio.to_thread(
            partial(
                commit_remote_tool_lease_change,
                state, session_id=sid, turn_id=turn_id_value,
                requested_call_ids=call_ids, kind="remote_tool_leases",
                live=lambda: ctx.sessions.get(sid) is state,
                expected_turn=expected_turn,
                change=lambda: claim_remote_tool_leases(
                    state, turn_id=turn_id_value, call_ids=call_ids,
                    executor_id=executor_id,
                    supports_result_replay=body.get("supports_result_replay") is True,
                    supports_default_receipts=body.get("supports_default_receipts") is True,
                    delivery_only=delivery_only,
                    receipt_local_paths=body.get("receipt_local_paths"),
                    claim_id=claim_id,
                    executor_context_id=str(body.get("executor_context_id") or "") or None,
                ),
            )
        )
        if lease_change is None:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        granted, busy = lease_change
        if granted:
            checkpoint = state.get("_session_checkpoint")
            if callable(checkpoint):
                checkpoint()
            if ctx.sessions.get(sid) is not state or not lease_turn_allows_execution(
                state, turn_id_value, expected_turn,
            ):
                granted, busy = {}, list(dict.fromkeys((*busy, *granted)))
        if granted:
            from tars.server.restart_resume_recovery import resume_suspended_remote_turn

            resume_suspended_remote_turn(ctx, sid, state, signal_loop=asyncio.get_running_loop())
        return JSONResponse({"ok": True, "leases": granted, "busy_call_ids": busy})

    @app.post("/api/tool-execution-leases/renew")
    async def api_renew_tool_execution_leases(request: Request) -> JSONResponse:
        body = await request.json()
        sid = str(body.get("session_id") or "")
        turn_id = body.get("turn_id")
        raw_tokens = body.get("lease_tokens")
        if not isinstance(raw_tokens, dict):
            return JSONResponse({"ok": False, "error": "invalid lease renewal"}, status_code=400)
        lease_tokens = {
            str(call_id): str(token)
            for call_id, token in raw_tokens.items()
            if str(call_id) and isinstance(token, str) and token
        }
        await asyncio.to_thread(wait_for_startup_session, ctx, sid)
        state = ctx.sessions.get(sid)
        if state is None:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        if not session_matches_request(state, user_id=user_id):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        turn_id_value = turn_id if isinstance(turn_id, int) else None
        expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        lease_change = await asyncio.to_thread(
            partial(
                commit_remote_tool_lease_change,
                state, session_id=sid, turn_id=turn_id_value,
                requested_call_ids=list(lease_tokens), kind="remote_tool_lease_renewal",
                live=lambda: ctx.sessions.get(sid) is state,
                expected_turn=expected_turn,
                change=lambda: renew_remote_tool_leases(
                    state, turn_id=turn_id_value, lease_tokens=lease_tokens,
                ),
            )
        )
        if lease_change is None:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        renewed, rejected = lease_change
        if renewed:
            checkpoint = state.get("_session_checkpoint")
            if callable(checkpoint):
                checkpoint()
            if ctx.sessions.get(sid) is not state or not lease_turn_allows_execution(
                state, turn_id_value, expected_turn,
            ):
                renewed, rejected = {}, list(dict.fromkeys((*rejected, *renewed)))
        return JSONResponse({"ok": True, "leases": renewed, "rejected_call_ids": rejected})

    @app.post("/api/tool-results")
    async def api_tool_results(request: Request) -> JSONResponse:
        body = await request.json()
        sid = body.get("session_id", "")
        results = body.get("results", [])
        lease_tokens = body.get("lease_tokens", {})
        submitted_results = results if isinstance(results, list) else []
        if not isinstance(lease_tokens, dict):
            lease_tokens = {}
        result_count = len(results) if isinstance(results, list) else 0
        await asyncio.to_thread(wait_for_startup_session, ctx, sid)
        state = ctx.sessions.get(sid)
        if state is not None:
            user_id = request_user_id(
                request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
            )
            if not session_matches_request(state, user_id=user_id):
                _log.warning(
                    "tool-results rejected: session %s owned by different user",
                    sid,
                )
                return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        if state is None:
            # If the sid looks like a real session UUID the most likely cause
            # is that ACA routed this POST to a DIFFERENT replica than the
            # one running the turn — in-memory `ctx.sessions` is per-process,
            # so the originating worker is still blocked on its own
            # `_tool_result_queue` while this replica throws the payload
            # away. The backend must run as a single replica.
            looks_like_session_uuid = len(sid) == 36 and sid.count("-") == 4
            if looks_like_session_uuid:
                _log.warning(
                    "tool-results arrived for unknown session sid=%s results=%d — "
                    "if tars-backend has more than one replica this is the multi-replica "
                    "split signature (the originating worker is waiting on a queue this "
                    "replica cannot see); enforce min/max-replicas=1.",
                    sid,
                    result_count,
                )
            else:
                _log.info(
                    "tool-results arrived for unknown session; ignoring stale "
                    "delivery sid=%s results=%d",
                    sid,
                    result_count,
                )
            return JSONResponse(
                {"ok": True, "ignored": True, "reason": "session not found"}
            )
        turn_id = body.get("turn_id", state.get("_current_turn_id"))
        if turn_id is not None and type(turn_id) is not int:
            return JSONResponse({"ok": False, "error": "invalid turn id"}, status_code=400)
        tokens = {str(call_id): str(token) for call_id, token in lease_tokens.items()}
        outcome = await asyncio.to_thread(
            partial(
                commit_remote_tool_results, ctx, state, session_id=sid,
                turn_id=turn_id, submitted_results=submitted_results,
                lease_tokens=tokens,
            )
        )
        if not outcome.get("accepted_call_ids"):
            return JSONResponse(outcome)
        checkpoint = state.get("_session_checkpoint")
        if callable(checkpoint):
            checkpoint()
        from tars.server.restart_resume_recovery import resume_suspended_remote_turn

        resume_suspended_remote_turn(
            ctx, sid, state, signal_loop=asyncio.get_running_loop(),
        )
        signal_session_update(ctx, sid)
        return JSONResponse(outcome)

    async def _cancel_session_turn(request: Request, sid: str | None) -> JSONResponse:
        if not sid or sid not in ctx.sessions:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        state = ctx.sessions[sid]
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        if not session_matches_request(state, user_id=user_id):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        expected_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        requested_admission = pending_chat_admission(state)
        requested_uid = request.headers.get("X-TARS-Turn-UID")
        saved = asyncio.get_running_loop().create_future()
        drained = asyncio.Event()

        def cancel_current_turn() -> tuple[tuple, dict, CancellationCommit | None] | None:
            with steering_lock(state):
                current_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
                if ctx.sessions.get(sid) is not state or not (
                    current_turn == expected_turn
                    or requested_admission is not None and current_turn == requested_admission.identity
                ):
                    return None
                turn_id = state.get("_current_turn_id")
                admission = pending_chat_admission(state)
                target_uid = admission.turn_uid if admission is not None else current_turn[0]
                if requested_uid is not None and requested_uid != target_uid:
                    return None
                staged_admission = admission is not None and admission.turn_uid != current_turn[0]
                if ((not staged_admission or admission.cancelled) and isinstance(turn_id, int)
                        and has_terminal_assistant_message(state, turn_id)):
                    return current_turn, {
                        "ok": True, "released": 0,
                        "cancellation_requested": False, "local_processes": [],
                        "cleanup_errors": [],
                        "external_outcome": "unknown",
                    }, current_cancellation_commit(state, turn_id)
                running = admission is not None or bool(state.get("_turn_in_flight")) or (
                    turn_id is not None and state.get("_running_turn_id") == turn_id
                )
                if admission is not None:
                    admission.cancelled = True
                scope = revoke_interrupted_execution(state)
                if running and turn_id is not None:
                    state["_turn_completion_pending"] = True
                    if not staged_admission:
                        _record_interrupted_turn(
                            state, assistant_text="Turn cancelled by user.",
                            reason="cancelled", detail="api_cancel",
                        )
                    state[CANCELLATION_COMMIT] = CancellationCommit(turn_id, current_turn[0], saved, drained)
                slots = state.get("_active_turn_slots")
                released = _release_session_slots(slots if isinstance(slots, list) else None)
                if isinstance(slots, list):
                    slots.clear()
                local_processes, cleanup_errors = stop_interrupted_work(state, scope)
                return (state.get("_current_turn_uid"), state.get("_turn_token")), {
                    "ok": True, "released": released,
                    "cancellation_requested": running,
                    "local_processes": local_processes,
                    "cleanup_errors": cleanup_errors,
                    "external_outcome": "unknown",
                }, None

        def cancellation_response(result: dict, error: str | None) -> JSONResponse:
            result["session_draining"] = session_is_draining(state, ctx.locks.get(sid))
            if error is not None:
                return JSONResponse(
                    {**result, "ok": False, "error": "Cancellation persistence failed."},
                    status_code=503,
                )
            return JSONResponse(result)

        async def cancel_and_save() -> JSONResponse:
            error = "Cancellation persistence was not confirmed."
            try:
                cancellation = await asyncio.to_thread(cancel_current_turn)
                if cancellation is None:
                    return JSONResponse(
                        {"ok": False, "error": "turn changed before cancellation"}, status_code=409,
                    )
                cancelled_turn, result, existing = cancellation
                if existing is not None and (
                    not existing.saved.done() or existing.saved.result() is None
                ):
                    error = await asyncio.shield(existing.saved)
                    return cancellation_response(result, error)

                def finish_cancellation() -> None:
                    with steering_lock(state):
                        if ctx.sessions.get(sid) is not state or (
                            state.get("_current_turn_uid"), state.get("_turn_token")
                        ) != cancelled_turn:
                            return
                        state.pop("_turn_completion_pending", None)
                        if error is None:
                            state.pop("_terminal_persistence_error", None)
                        else:
                            state["_terminal_persistence_error"] = error
                            state["last_exception"] = error

                try:
                    save_cancelled = partial(_save_session, expected_turn=cancelled_turn)
                    if not await persist_session(save_cancelled, ctx.working_dir, sid, state):
                        reason = state.get("_last_session_save_error") or "snapshot was not committed"
                        raise RuntimeError(f"Session {sid} cancellation save failed: {reason}")
                except Exception as exc:
                    _log.exception("session cancellation save failed for %s", sid)
                    error = assistant_exception_text(exc)
                else:
                    error = None
                await asyncio.to_thread(finish_cancellation)
                saved.set_result(error)
                signal_session_update(ctx, sid)
                return cancellation_response(result, error)
            finally:
                if not saved.done():
                    saved.set_result(error)

        return await finish_cancellation_in_background(cancel_and_save())

    @app.post("/api/cancel")
    async def api_cancel(request: Request) -> JSONResponse:
        return await _cancel_session_turn(
            request, _session_id(request) or _request_session_id(request),
        )

    @app.post("/api/sessions/{session_id}/cancel")
    async def api_session_cancel(session_id: str, request: Request) -> JSONResponse:
        return await _cancel_session_turn(request, session_id)

    register_turn_route(app, ctx)
