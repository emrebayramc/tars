"""Owner-authorized, on-demand access to captured provider request bodies."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from tars.llm_request_store import CaptureReadError, list_requests, load_request, request_store_path
from tars.server.server_context import ServerContext, is_client_session_id, request_workspace_dir
from tars.server.session_route_helpers import load_session_state_for_owner_check, resolve_user
from tars.server.session_store import session_matches_request, session_path, session_save_lock

_NO_CACHE = {"Cache-Control": "no-store"}
_log = logging.getLogger("tars.server")


def register_llm_request_routes(app: FastAPI, ctx: ServerContext) -> None:
    def authorized_store(session_id: str, request: Request) -> Path | JSONResponse:
        workspace_dir = request_workspace_dir(request)
        data = load_session_state_for_owner_check(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404, headers=_NO_CACHE)
        if not session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir,
        ):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=_NO_CACHE)
        return request_store_path(session_path(working_dir=ctx.working_dir, session_id=session_id))

    @app.get("/api/sessions/{session_id}/llm-requests")
    def api_llm_requests(
        session_id: str, request: Request, turn_uid: str | None = None,
        before: str | None = None,
    ) -> JSONResponse:
        if not is_client_session_id(session_id):
            return JSONResponse({"error": "Invalid session id"}, status_code=400, headers=_NO_CACHE)
        with session_save_lock(session_id):
            store = authorized_store(session_id, request)
            if isinstance(store, JSONResponse):
                return store
            state = ctx.sessions.get(session_id)
            if state is None:
                state = json.loads(session_path(
                    working_dir=ctx.working_dir, session_id=session_id,
                ).read_text(encoding="utf-8"))
            failures = [
                failure for failure in state.get("_llm_request_capture_failures", [])
                if turn_uid is None or failure.get("turn_uid") in (None, turn_uid)
            ]
            listing = list_requests(store, turn_uid=turn_uid, before=before)
            return JSONResponse({
                "session_id": session_id,
                "capture_failures": [*failures, *listing.pop("read_failures")],
                **listing,
            }, headers=_NO_CACHE)

    @app.get("/api/sessions/{session_id}/llm-requests/{request_id}")
    def api_llm_request_body(session_id: str, request_id: str, request: Request) -> Response:
        if not is_client_session_id(session_id):
            return JSONResponse({"error": "Invalid session id"}, status_code=400, headers=_NO_CACHE)
        with session_save_lock(session_id):
            store = authorized_store(session_id, request)
            if isinstance(store, JSONResponse):
                return store
            try:
                captured = load_request(store, request_id)
            except CaptureReadError as error:
                _log.warning("failed to read captured llm request %s: %s", request_id, error)
                return JSONResponse(
                    {
                        "error": "Stored request payload is unreadable",
                        "id": request_id,
                        "purpose": "capture_read",
                    },
                    status_code=500,
                    headers=_NO_CACHE,
                )
            if captured is None:
                return JSONResponse({"error": "Request payload not captured"}, status_code=404, headers=_NO_CACHE)
            metadata, body = captured
        return Response(content=body, media_type="application/json", headers={
            **_NO_CACHE,
            "X-Content-Type-Options": "nosniff",
            "X-TARS-Body-SHA256": metadata["sha256"],
            "Content-Disposition": f'attachment; filename="llm-request-{metadata["id"]}.json"',
        })
