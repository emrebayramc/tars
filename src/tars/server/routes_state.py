from __future__ import annotations

import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.agentic.context.context_telemetry import context_inspector_payload
from tars.agentic.model.active_model_state import active_model_payload
from tars.agentic.objective.objective_compatibility import compatibility_snapshot
from tars.agentic.usage._usage import usage_payload
from tars.server.agent_turns import max_concurrent_agent_turns, snapshot_active_agent_turns
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import _request_session_id, _validated_session_id
from tars.server.queued_turn_receipts import accepted_queue_origin_ids, accepted_queued_message_ids
from tars.server.routes_repositories import repositories_payload
from tars.server.server_context import (
    ServerContext,
    get_or_create_state,
    request_user_id,
    request_workspace_dir,
)
from tars.server.session_history_delta import build_history_sync
from tars.server.session_listing import list_sessions as _list_sessions
from tars.server.session_listing import session_display_title
from tars.server.session_route_helpers import load_session_state_for_owner_check
from tars.server.session_store import session_matches_request, session_path
from tars.server.session_view import session_turns_view
from tars.server.stream_state import _live_stream_snapshot, _pending_badge
from tars.server.turn_cancellation import session_is_draining
from tars.skills.runtime_state import skills_payload


def _resolve_user(ctx: ServerContext, request: Request) -> str:
    return request_user_id(
        request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
    )


def _requested_session_id(request: Request) -> str | None:
    return _validated_session_id(request.query_params.get("session_id"))


def _session_list_with_selected(
    sessions: list[dict[str, str]], *, session_id: str, state: dict[str, object]
) -> list[dict[str, str]]:
    if any(str(item.get("id") or "") == session_id for item in sessions):
        return sessions
    selected = {
        "id": session_id,
        "title": session_display_title(state),
        "updated_at": str(state.get("updated_at") or ""),
        "working_dir": str(state.get("working_dir") or ""),
        "repository_id": str(state.get("repository_id") or ""),
    }
    return [selected, *sessions]


def register_state_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/sessions")
    def api_sessions_create(request: Request) -> JSONResponse:
        user_id = _resolve_user(ctx, request)
        workspace_dir = request_workspace_dir(request)
        session_id, _state, _created = get_or_create_state(
            ctx, sid=None, user_id=user_id, workspace_dir=workspace_dir
        )
        return JSONResponse({"ok": True, "session_id": session_id})

    @app.get("/api/auth/me")
    def api_auth_me(request: Request) -> JSONResponse:
        return JSONResponse({"user_id": _resolve_user(ctx, request)})

    @app.get("/api/state")
    def api_state(request: Request) -> JSONResponse:
        project = request_workspace_dir(request)
        user_id = _resolve_user(ctx, request)
        existing_sid = _requested_session_id(request) or _request_session_id(request)
        sid: str
        state: dict
        cookie_sid: str | None = None
        requested_sid = _requested_session_id(request)
        if (
            requested_sid
            and requested_sid not in ctx.sessions
            and not session_path(working_dir=ctx.working_dir, session_id=requested_sid).exists()
        ):
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        if existing_sid:
            candidate = load_session_state_for_owner_check(ctx, existing_sid)
            if candidate is not None and session_matches_request(
                candidate, user_id=user_id, workspace_dir=project
            ):
                sid, state, _ = get_or_create_state(
                    ctx, sid=existing_sid, user_id=user_id, workspace_dir=project
                )
                if sid != existing_sid:
                    ctx.sessions.pop(sid, None)
                    ctx.locks.pop(sid, None)
                    sid, state, _ = get_or_create_state(
                        ctx, sid=None, user_id=user_id, workspace_dir=project
                    )
                    cookie_sid = sid
            else:
                sid, state, _ = get_or_create_state(
                    ctx, sid=None, user_id=user_id, workspace_dir=project
                )
                cookie_sid = sid
        else:
            recent = _list_sessions(
                working_dir=ctx.working_dir,
                project_dir=project,
                user_id=user_id,
                limit=1,
                per_repository_limit=0,
            )
            if recent:
                sid, state, _ = get_or_create_state(
                    ctx, sid=recent[0]["id"], user_id=user_id, workspace_dir=project
                )
            else:
                sid, state, _ = get_or_create_state(
                    ctx, sid=None, user_id=user_id, workspace_dir=project
                )
            cookie_sid = sid

        user_label = os.environ.get("TARS_USER_LABEL") or user_id or "You"
        lock = ctx.locks.get(sid)
        turn_active = bool(lock and lock.locked())
        active_turns = snapshot_active_agent_turns()
        max_turns = max_concurrent_agent_turns()
        history_sync = build_history_sync(
            state["history"], state=state,
            known_length=request.query_params.get("known_history_length"),
            known_fingerprint=request.query_params.get("known_history_fingerprint"),
        )
        payload = {
            "session_id": sid,
            "user_id": user_id,
            "sessions": _session_list_with_selected(
                _list_sessions(
                    working_dir=ctx.working_dir, project_dir=None, user_id=user_id
                ),
                session_id=sid,
                state=state,
            ),
            "repositories": repositories_payload(ctx, user_id),
            **history_sync,
            "turns": session_turns_view(state.get("turns")),
            "accepted_queued_message_ids": accepted_queued_message_ids(state),
            "accepted_queue_origin_ids": accepted_queue_origin_ids(state),
            "live_stream": _live_stream_snapshot(state),
            "working_dir": state["working_dir"],
            "repository_id": state.get("repository_id") or "",
            "pending": _pending_badge(state),
            "user_label": user_label,
            "file_changes": state.get("_file_changes") or [],
            "turn_evidence_rounds": state.get("_turn_evidence_rounds") or [],
            "context_inspector": context_inspector_payload(state),
            "skills": skills_payload(state),
            "active_model": active_model_payload(state),
            "session_model": str(state.get("_session_model") or ""),
            "usage": usage_payload(state),
            "main_objective": str(state.get("main_objective") or ""),
            **compatibility_snapshot(state),
            "turn_active": turn_active,
            "session_draining": session_is_draining(state, lock),
            "active_agent_turns": active_turns,
            "max_concurrent_turns": max_turns,
            "server_load": "busy" if active_turns > 0 else "idle",
        }
        response = JSONResponse(payload)
        if cookie_sid:
            response.set_cookie("tars_session", cookie_sid, httponly=True, samesite="lax")
        return response
