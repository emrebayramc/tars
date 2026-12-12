"""Terminal events require a committed final turn snapshot."""

from __future__ import annotations

import asyncio
import concurrent.futures

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tars.server import routes_runtime, turn_jobs
from tars.server.routes_watch import register_watch_route
from tars.server.server_context import ServerContext, get_or_create_state
from tars.server.stream_terminal import terminal_assistant_payload_if_ready


async def _complete(state, updates):
    lock = asyncio.Lock()
    await lock.acquire()
    future = concurrent.futures.Future()
    future.set_result(None)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        await turn_jobs.run_turn_completion(
            future, ctx=None, session_id="session", state=state, lock=lock,
            working_dir="/workspace", turn_id=1,
            turn_token="original", on_update=lambda: updates.append(True), executor=executor,
        )
    assert not lock.locked()


def _terminal_payload(state):
    return terminal_assistant_payload_if_ready(
        state=state, session_id="session", sessions=[],
    )


def _state():
    return {
        "_current_turn_id": 1, "_turn_token": "original", "_turn_completion_pending": True,
        "history": [{"role": "assistant", "content": "finished", "turn_id": 1}],
    }






def test_watch_reports_terminal_save_failure_as_error(tmp_path):
    ctx = ServerContext(working_dir=str(tmp_path), tracer=None)
    session_id, state, _ = get_or_create_state(ctx, sid=None)
    state.update(_state())
    state.pop("_turn_completion_pending")
    state["_terminal_persistence_error"] = "ERROR: OSError: disk unavailable"
    app = FastAPI()
    register_watch_route(app, ctx)

    response = TestClient(app).get(f"/api/sessions/{session_id}/watch")

    assert response.status_code == 200
    assert "event: error" in response.text
    assert "disk unavailable" in response.text
    assert "event: done" not in response.text


@pytest.mark.parametrize("raises", [True, False])
def test_cancel_save_failure_releases_watch_with_error(tmp_path, monkeypatch, raises):
    ctx = ServerContext(working_dir=str(tmp_path), tracer=None)
    session_id, state, _ = get_or_create_state(ctx, sid=None)
    state.update(_state())

    async def save(*args):
        if raises:
            raise OSError("disk unavailable")

    monkeypatch.setattr(routes_runtime, "persist_session", save)
    app = FastAPI()
    routes_runtime.register_runtime_routes(app, ctx)
    client = TestClient(app)

    response = client.post(f"/api/sessions/{session_id}/cancel")
    watched = client.get(f"/api/sessions/{session_id}/watch")

    assert response.status_code == 503
    assert not response.json()["ok"]
    assert "_turn_completion_pending" not in state
    assert "event: error" in watched.text
    assert "event: done" not in watched.text


def test_successful_cancel_releases_watch_after_commit(tmp_path):
    ctx = ServerContext(working_dir=str(tmp_path), tracer=None)
    session_id, state, _ = get_or_create_state(ctx, sid=None)
    state.update(_state())
    app = FastAPI()
    routes_runtime.register_runtime_routes(app, ctx)
    client = TestClient(app)

    response = client.post(f"/api/sessions/{session_id}/cancel")
    watched = client.get(f"/api/sessions/{session_id}/watch")

    assert response.status_code == 200
    assert "_turn_completion_pending" not in state
    assert "event: done" in watched.text
    assert "event: error" not in watched.text
