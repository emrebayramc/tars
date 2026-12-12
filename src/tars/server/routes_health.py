"""`/api/health` and `/api/metrics` — O(1) liveness and metrics snapshot."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from tars import TARS_BUILD
from tars.channels.manager import ChannelManager
from tars.server.agent_turns import max_concurrent_agent_turns


def build_health_router(
    *,
    working_dir: str,
    channel_mgr: ChannelManager,
    snapshot_active_agent_turns: Callable[[], int],
) -> APIRouter:
    r = APIRouter()

    @r.get("/api/health")
    async def api_health() -> JSONResponse:
        n = snapshot_active_agent_turns()
        max_turns = max_concurrent_agent_turns()
        return JSONResponse({
            "status": "ok",
            "build": TARS_BUILD,
            "working_dir": working_dir,
            "channels": channel_mgr.active_channels,
            "active_agent_turns": n,
            "max_concurrent_turns": max_turns,
            "load": "busy" if n > 0 else "idle",
        })

    @r.get("/api/health/ready")
    async def api_health_ready() -> JSONResponse:
        started = time.monotonic()
        await asyncio.sleep(0)
        loop_latency_ms = (time.monotonic() - started) * 1000.0
        if loop_latency_ms > 500.0:
            return JSONResponse(
                {"status": "not_ready", "loop_latency_ms": loop_latency_ms},
                status_code=503,
            )
        return JSONResponse({"status": "ready", "loop_latency_ms": loop_latency_ms})

    @r.get("/api/metrics")
    def api_metrics() -> JSONResponse:
        from tars.metrics import get_metrics

        return JSONResponse(get_metrics().snapshot())

    return r
