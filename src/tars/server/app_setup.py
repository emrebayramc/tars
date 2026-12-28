# ruff: noqa: E402
# Startup capture intentionally precedes workspace-aware imports.
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from tars.execution_policy import freeze_startup_policy

freeze_startup_policy()

from tars.agentic.integrations.chrome_pairing_config import (
    configure_backend_users,
    freeze_pairing_configuration,
)

freeze_pairing_configuration()

from fastapi import FastAPI

from tars.channels.manager import ChannelManager
from tars.hooks import load_plugins
from tars.server import agent_turns as _agent_turns
from tars.server import postgres_checkpoint
from tars.server.auth import load_auth_config
from tars.server.chrome_connect import (
    build_connect_router,
    remove_local_backend_record,
    write_local_backend_record,
)
from tars.server.repository_identities import configure_identity_store
from tars.server.repository_preferences import RepositoryPreferencesStore
from tars.server.request_workspace import WorkspaceRequestError, workspace_error_response
from tars.server.routes_health import build_health_router
from tars.server.server_auth import auth_middleware_class
from tars.server.server_context import ServerContext
from tars.server.session_listing import migrate_persisted_session_identities
from tars.server.workspace_registry import ManagedWorkspaceStore
from tars.telemetry import setup_otel

_log = logging.getLogger("tars.server")


def build_app(
    *, working_dir: str
) -> tuple[FastAPI, ServerContext]:
    """Build the shared FastAPI app and its process-lifetime dependencies."""
    setup_otel(
        os.environ.get("OTEL_SERVICE_NAME") or "tars",
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or None,
    )
    load_plugins(working_dir)
    configure_identity_store(working_dir=working_dir)

    channel_mgr = ChannelManager(working_dir=working_dir)
    ctx = ServerContext(working_dir=working_dir)
    from tars.agentic.objective.objective_storage import objective_storage

    ctx.objective_storage = objective_storage()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from tars.local_processes import accept_local_processes, shut_down_local_processes
        from tars.metrics import get_metrics
        from tars.server.session_recovery import schedule_startup_reconcile

        if postgres_checkpoint.enabled():
            await asyncio.to_thread(postgres_checkpoint.check_ready)
        get_metrics().load(working_dir)
        migrated = await asyncio.to_thread(
            migrate_persisted_session_identities,
            working_dir=working_dir, default_user_id=auth_cfg.default_user_id,
        )
        if migrated:
            _log.info("migrated identities for %d persisted sessions", migrated)
        await channel_mgr.start_all()
        active = channel_mgr.active_channels
        if active:
            _log.info("channels started: %s", active)
        accept_local_processes()
        schedule_startup_reconcile(ctx)
        write_local_backend_record()
        try:
            yield
        finally:
            remove_local_backend_record()
        await asyncio.to_thread(shut_down_local_processes)
        from tars.agentic.integrations.local_browser import close_all_browser_sessions

        await asyncio.to_thread(close_all_browser_sessions)
        await channel_mgr.stop_all()

    auth_cfg = load_auth_config()
    user_ids = set(auth_cfg.user_keys)
    if auth_cfg.legacy_key or not user_ids:
        user_ids.add(auth_cfg.default_user_id)
    configure_backend_users(user_ids=user_ids)
    ctx.auth = auth_cfg
    ctx.workspace_store = ManagedWorkspaceStore(working_dir=working_dir)
    ctx.repository_preferences = RepositoryPreferencesStore(working_dir=working_dir)
    app = FastAPI(lifespan=lifespan)
    app.include_router(build_connect_router())
    app.add_exception_handler(WorkspaceRequestError, workspace_error_response)
    app.add_middleware(auth_middleware_class(auth_cfg))
    app.include_router(
        build_health_router(
            working_dir=working_dir,
            channel_mgr=channel_mgr,
            snapshot_active_agent_turns=_agent_turns.snapshot_active_agent_turns,
        )
    )
    return app, ctx
