from __future__ import annotations

import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.chat_state import _now_utc
from tars.server.repository_context import (
    resolved_workspace_path,
)
from tars.server.server_context import (
    ServerContext,
    get_or_create_state,
    is_client_session_id,
    signal_session_update,
)
from tars.server.session_deletion import (
    delete_session_data,
    has_pending_session_deletion,
    pending_session_deletion_state,
)
from tars.server.session_listing import invalidate_session_list_cache
from tars.server.session_route_helpers import (
    list_sessions_for_user,
    load_session_state_for_owner_check,
    resolve_user,
    session_list_with_selected,
)
from tars.server.session_store import (
    save_session as _save_session,
)
from tars.server.session_store import session_matches_request, session_save_lock


def register_session_maintenance_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.patch("/api/sessions/{session_id}/title")
    async def api_sessions_rename(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        title = str(body.get("title") or "").strip()[:80]
        if not title:
            return JSONResponse({"ok": False, "error": "Missing title"}, status_code=400)
        user_id = resolve_user(ctx, request)
        requested_workspace = body.get("workspace_dir")
        if not isinstance(requested_workspace, str) or not requested_workspace.strip():
            requested_workspace = None
        requested_workspace = (
            resolved_workspace_path(requested_workspace)
            if requested_workspace
            else None
        )
        candidate = await asyncio.to_thread(load_session_state_for_owner_check, ctx, session_id)
        if candidate is None and not (
            is_client_session_id(session_id) and requested_workspace
        ):
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        matches_request = candidate is None or session_matches_request(
            candidate,
            user_id=user_id,
            workspace_dir=requested_workspace,
        )
        if not matches_request:
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        sid, state, _ = await asyncio.to_thread(
            get_or_create_state, ctx,
            sid=session_id,
            user_id=user_id,
            workspace_dir=requested_workspace,
        )
        state["title"] = title
        state["title_generated"] = True
        state["updated_at"] = _now_utc()
        await asyncio.to_thread(
            _save_session, working_dir=ctx.working_dir, session_id=sid, state=state,
        )
        invalidate_session_list_cache()
        signal_session_update(ctx, sid)
        sessions = session_list_with_selected(
            await asyncio.to_thread(list_sessions_for_user, ctx, user_id),
            selected_sid=sid,
            selected_state=state,
        )
        return JSONResponse(
            {"ok": True, "session_id": sid, "title": title, "sessions": sessions}
        )

    @app.delete("/api/sessions/{session_id}")
    def api_sessions_delete(session_id: str, request: Request) -> JSONResponse:
        user_id = resolve_user(ctx, request)
        with session_save_lock(session_id):
            candidate = load_session_state_for_owner_check(ctx, session_id)
            if candidate is None:
                candidate = pending_session_deletion_state(ctx, session_id)
                if candidate is None:
                    if has_pending_session_deletion(ctx, session_id):
                        return JSONResponse(
                            {"ok": False, "error": "session deletion is pending"},
                            status_code=409,
                        )
                    return JSONResponse({"ok": True})
            if not session_matches_request(candidate, user_id=user_id):
                return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
            delete_session_data(ctx, session_id, candidate)
        return JSONResponse({"ok": True})
