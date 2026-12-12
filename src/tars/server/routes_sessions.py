from __future__ import annotations

from fastapi import FastAPI

from tars.server.routes_llm_requests import register_llm_request_routes
from tars.server.routes_session_lifecycle import register_session_lifecycle_routes
from tars.server.routes_session_maintenance import register_session_maintenance_routes
from tars.server.routes_session_portability import register_session_portability_routes
from tars.server.server_context import ServerContext


def register_session_routes(app: FastAPI, ctx: ServerContext) -> None:
    register_llm_request_routes(app, ctx)
    register_session_lifecycle_routes(app, ctx)
    register_session_portability_routes(app, ctx)
    register_session_maintenance_routes(app, ctx)
