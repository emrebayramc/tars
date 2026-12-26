"""HTTP routes for user rules: one free-form blob (`~/.tars/user_rules.md`)
inlined into every turn's system prompt regardless of workspace.

The file is shared by every user of this server, so only admins may change it
(see `tars.server.auth`).

GET /api/user_rules        -> {"text": "<full body>"}
PUT /api/user_rules        body {"text": "..."} -> {"ok": true}

Also the folders outside a project that the calling user always allows TARS to change:

GET  /api/allowed_folders        -> {"folders": [...]}
POST /api/allowed_folders/remove body {"folder": "..."} -> {"folders": [...]}
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.project.allowed_folders import allowed_folders, remove_allowed_folder
from tars.project.user_rules import load_user_rules, save_user_rules
from tars.server.auth import LOCAL_USER_ID
from tars.server.server_context import ServerContext, request_user_id
from tars.server.session_route_helpers import admin_forbidden


def _user_id(ctx: ServerContext, request: Request) -> str:
    return request_user_id(request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID)


def register_rules_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/user_rules")
    def api_get_user_rules() -> JSONResponse:
        return JSONResponse({"text": load_user_rules()})

    @app.put("/api/user_rules")
    async def api_put_user_rules(request: Request) -> JSONResponse:
        forbidden = admin_forbidden(ctx, request)
        if forbidden is not None:
            return forbidden
        body = await request.json()
        text = str(body.get("text", ""))
        save_user_rules(text)
        return JSONResponse({"ok": True})

    @app.get("/api/allowed_folders")
    def api_get_allowed_folders(request: Request) -> JSONResponse:
        return JSONResponse({"folders": allowed_folders(_user_id(ctx, request))})

    @app.post("/api/allowed_folders/remove")
    async def api_remove_allowed_folder(request: Request) -> JSONResponse:
        body = await request.json()
        user_id = _user_id(ctx, request)
        remove_allowed_folder(user_id, str(body.get("folder", "")))
        return JSONResponse({"folders": allowed_folders(user_id)})
