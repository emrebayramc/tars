from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.server_context import ServerContext, get_or_create_state, request_user_id
from tars.server.session_listing import list_sessions, session_display_title
from tars.server.session_store import session_matches_request
from tars.server.workspace_registry import WorkspaceError, WorkspaceNotFoundError

_log = logging.getLogger("tars.server")


def _user_id(ctx: ServerContext, request: Request) -> str:
    return request_user_id(request, default=ctx.auth.default_user_id if ctx.auth else "local")


def _error_response(error: WorkspaceError) -> JSONResponse:
    if isinstance(error, WorkspaceNotFoundError):
        return JSONResponse({"error": "workspace not found"}, status_code=404)
    _log.warning("workspace request failed: %s", error)
    return JSONResponse({"error": "Invalid workspace request"}, status_code=400)


def _request_body(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _workspace_sessions(
    ctx: ServerContext, *, user_id: str, workspace_dir: str
) -> list[dict[str, str]]:
    sessions = list_sessions(
        working_dir=ctx.working_dir,
        project_dir=workspace_dir,
        user_id=user_id,
    )
    known_session_ids = {session["id"] for session in sessions}
    for session_id, state in ctx.sessions.items():
        if session_id in known_session_ids or not session_matches_request(
            state, user_id=user_id, workspace_dir=workspace_dir
        ):
            continue
        sessions.append(
            {
                "id": session_id,
                "title": session_display_title(state),
                "updated_at": str(state.get("updated_at") or ""),
                "working_dir": workspace_dir,
                "repository_id": str(state.get("repository_id") or ""),
            }
        )
    return sorted(sessions, key=lambda session: session.get("updated_at") or "", reverse=True)


def register_workspace_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/workspaces")
    def api_workspaces_list(request: Request) -> JSONResponse:
        user_id = _user_id(ctx, request)
        workspaces = [
            record.public_payload() for record in ctx.workspace_store.list_for_user(user_id)
        ]
        return JSONResponse({"workspaces": workspaces})

    @app.post("/api/workspaces/clone")
    async def api_workspaces_clone(request: Request) -> JSONResponse:
        body = _request_body(await request.json())
        if body is None:
            return JSONResponse({"error": "Invalid body"}, status_code=400)
        repo_url = body.get("repo_url") or body.get("repository_url")
        if not isinstance(repo_url, str):
            return JSONResponse({"error": "repo_url is required"}, status_code=400)
        name = body.get("name") if isinstance(body.get("name"), str) else None
        branch = body.get("branch") if isinstance(body.get("branch"), str) else None
        try:
            record = ctx.workspace_store.start_clone(
                user_id=_user_id(ctx, request), repo_url=repo_url, name=name, branch=branch
            )
        except WorkspaceError as error:
            return _error_response(error)
        return JSONResponse({"workspace": record.public_payload()}, status_code=202)

    @app.get("/api/workspaces/{workspace_id}")
    def api_workspaces_get(workspace_id: str, request: Request) -> JSONResponse:
        try:
            record = ctx.workspace_store.get_for_user(
                workspace_id=workspace_id, user_id=_user_id(ctx, request)
            )
        except WorkspaceError as error:
            return _error_response(error)
        return JSONResponse({"workspace": record.public_payload()})

    @app.get("/api/workspaces/{workspace_id}/tree")
    def api_workspaces_tree(workspace_id: str, request: Request) -> JSONResponse:
        raw_depth = request.query_params.get("depth") or "2"
        try:
            depth = int(raw_depth)
        except ValueError:
            return JSONResponse({"error": "depth must be an integer"}, status_code=400)
        try:
            tree = ctx.workspace_store.tree_for_user(
                workspace_id=workspace_id,
                user_id=_user_id(ctx, request),
                relative_path=request.query_params.get("path") or "",
                depth=depth,
            )
        except WorkspaceError as error:
            return _error_response(error)
        return JSONResponse(tree)

    @app.get("/api/workspaces/{workspace_id}/sessions")
    def api_workspaces_sessions(workspace_id: str, request: Request) -> JSONResponse:
        user_id = _user_id(ctx, request)
        try:
            workspace_dir = ctx.workspace_store.path_for_user(
                workspace_id=workspace_id, user_id=user_id
            )
        except WorkspaceError as error:
            return _error_response(error)
        return JSONResponse(
            {
                "workspace_id": workspace_id,
                "sessions": _workspace_sessions(
                    ctx, user_id=user_id, workspace_dir=workspace_dir
                ),
            }
        )

    @app.post("/api/workspaces/{workspace_id}/sessions")
    def api_workspaces_new_session(workspace_id: str, request: Request) -> JSONResponse:
        user_id = _user_id(ctx, request)
        try:
            workspace_dir = ctx.workspace_store.path_for_user(
                workspace_id=workspace_id, user_id=user_id
            )
        except WorkspaceError as error:
            return _error_response(error)
        session_id, _state, _created = get_or_create_state(
            ctx, sid=None, user_id=user_id, workspace_dir=workspace_dir
        )
        return JSONResponse({"ok": True, "workspace_id": workspace_id, "session_id": session_id})
