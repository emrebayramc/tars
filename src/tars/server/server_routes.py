from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from tars.server.routes_chat import register_chat_routes
from tars.server.routes_codebase import register_codebase_routes
from tars.server.routes_media import register_media_routes
from tars.server.routes_repositories import register_repository_routes
from tars.server.routes_rules import register_rules_routes
from tars.server.routes_runtime import register_runtime_routes
from tars.server.routes_sessions import register_session_routes
from tars.server.routes_settings import register_settings_routes
from tars.server.routes_state import register_state_routes
from tars.server.routes_turn_injections import register_turn_injection_routes
from tars.server.routes_workspaces import register_workspace_routes


def register_app_routes(app: FastAPI, ctx: Any) -> None:
    register_state_routes(app, ctx)
    register_chat_routes(app, ctx)
    register_session_routes(app, ctx)
    register_runtime_routes(app, ctx)
    register_turn_injection_routes(app, ctx)
    register_settings_routes(app, ctx)
    register_rules_routes(app, ctx)
    register_codebase_routes(app, ctx)
    register_media_routes(app, ctx)
    register_workspace_routes(app, ctx)
    register_repository_routes(app, ctx)
