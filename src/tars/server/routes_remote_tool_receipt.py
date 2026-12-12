"""Observe IDE dispatch receipt without granting permission to execute."""

from __future__ import annotations

import asyncio
import time
from copy import deepcopy
from functools import partial
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.auth import LOCAL_USER_ID
from tars.server.remote_tool_inbox import pending_tool_call_ids
from tars.server.server_context import ServerContext, request_user_id, wait_for_startup_session
from tars.server.session_store import session_matches_request, session_save_lock


def _record_dispatch_receipt(
    ctx: ServerContext, state: dict[str, Any], *, sid: str, turn_id: int,
    call_ids: list[str], executor_id: str, observer_id: str, phase: str,
) -> tuple[list[str], bool]:
    with session_save_lock(sid):
        if (state.get("_session_deleted") or ctx.sessions.get(sid) is not state
                or (phase == "preflight_failed" and state.get("_current_turn_id") != turn_id)):
            return [], False
        pending = (
            pending_tool_call_ids(state)
            if state.get("_current_turn_id") == turn_id else set()
        )
        by_turn = state.get("_remote_tool_execution_by_turn")
        telemetry = by_turn.get(str(turn_id)) if isinstance(by_turn, dict) else None
        calls = telemetry.get("calls") if isinstance(telemetry, dict) else None
        if not isinstance(calls, dict):
            return [], False
        received_at = time.time()
        accepted: list[str] = []
        changed = False
        previous_calls: dict[str, dict[str, Any]] = {}
        for call_id in dict.fromkeys(call_ids):
            call = calls.get(call_id)
            if not isinstance(call, dict):
                continue
            completed = isinstance(call.get("completion_callback_at"), (int, float))
            if call_id not in pending:
                if phase == "received" and completed:
                    accepted.append(call_id)
                continue
            previous_calls[call_id] = deepcopy(call)
            if not isinstance(call.get("dispatch_received_at"), (int, float)):
                call["dispatch_received_at"] = received_at
                call["dispatch_executor_id"] = executor_id
                changed = True
            observers = call.setdefault("dispatch_observers", {})
            if not isinstance(observers, dict):
                continue
            observer = observers.setdefault(observer_id, {})
            if not isinstance(observer, dict):
                continue
            if not isinstance(observer.get("received_at"), (int, float)):
                observer["received_at"] = received_at
                observer["executor_id"] = executor_id
                changed = True
            if phase == "preflight_failed" and not isinstance(
                observer.get("preflight_failed_at"), (int, float)
            ):
                observer["preflight_failed_at"] = received_at
                changed = True
            accepted.append(call_id)
        if changed:
            journal = state.get("_session_journal")
            try:
                if callable(journal):
                    journal({
                        "kind": "remote_tool_dispatch_observation",
                        "turn_id": turn_id,
                        "call_ids": accepted,
                    })
            except BaseException:
                for call_id, previous in previous_calls.items():
                    calls[call_id] = previous
                raise
        return accepted, changed


def register_remote_tool_receipt_route(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/tool-dispatch-receipts")
    async def api_tool_dispatch_receipts(request: Request) -> JSONResponse:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "invalid dispatch receipt"}, status_code=400)
        sid = body.get("session_id")
        turn_id = body.get("turn_id")
        executor_id = body.get("executor_id")
        observer_id = body.get("observer_id")
        call_ids = body.get("call_ids")
        phase = body.get("phase")
        if (not isinstance(sid, str) or not isinstance(executor_id, str) or not executor_id
                or not isinstance(observer_id, str) or not observer_id
                or type(turn_id) is not int or not isinstance(call_ids, list)
                or not isinstance(phase, str) or phase not in {"received", "preflight_failed"}
                or not call_ids or any(not isinstance(call_id, str) or not call_id for call_id in call_ids)):
            return JSONResponse({"ok": False, "error": "invalid dispatch receipt"}, status_code=400)
        await asyncio.to_thread(wait_for_startup_session, ctx, sid)
        state = ctx.sessions.get(sid)
        if state is None:
            return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        if not session_matches_request(state, user_id=user_id):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        accepted, changed = await asyncio.to_thread(partial(
            _record_dispatch_receipt, ctx, state, sid=sid, turn_id=turn_id,
            call_ids=call_ids, executor_id=executor_id, observer_id=observer_id, phase=phase,
        ))
        if changed:
            checkpoint = state.get("_session_checkpoint")
            if callable(checkpoint):
                checkpoint()
        if accepted and phase == "preflight_failed":
            from tars.server.restart_resume_recovery import resume_suspended_remote_turn

            resume_suspended_remote_turn(ctx, sid, state, signal_loop=asyncio.get_running_loop())
        return JSONResponse({"ok": True, "accepted_call_ids": accepted})
