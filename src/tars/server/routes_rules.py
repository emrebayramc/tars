"""HTTP routes for user rules: one free-form blob (`~/.tars/user_rules.md`)
inlined into every turn's system prompt regardless of workspace.

The file is shared by every user of this server, so only admins may change it
(see `tars.server.auth`).

GET /api/user_rules        -> {"text": "<full body>"}
PUT /api/user_rules        body {"text": "..."} -> {"ok": true}
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.project.user_rules import load_user_rules, save_user_rules
from tars.server.server_context import ServerContext
from tars.server.session_route_helpers import admin_forbidden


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
