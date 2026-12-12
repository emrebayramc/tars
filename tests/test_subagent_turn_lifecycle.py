from __future__ import annotations

import json
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tars.agentic import subagents
from tars.agentic.subagents import background_delivery, registry
from tars.agentic.subagents.checkpoint import IncompleteTask
from tars.server import routes_runtime, stream_state
from tars.server.server_context import ServerContext, get_or_create_state


def start_task(tmp_path, monkeypatch, owner_session_id=None):
    registry.reset_for_tests()
    monkeypatch.setattr(registry, "_new_output_file", lambda _task_id: tmp_path / "task.log")
    started = threading.Event()

    def run(_path, cancelled):
        started.set()
        assert cancelled.wait(5)
        return "stopped"

    task = registry.spawn_background(
        "general", "work", run, task_id="bg-turn", owner_session_id=owner_session_id,
    )
    assert started.wait(2)
    return task


def test_api_cancel_stops_owned_background_worker(tmp_path, monkeypatch):
    ctx = ServerContext(working_dir=str(tmp_path), tracer=None)
    session_id, state, _ = get_or_create_state(ctx, sid=None)
    task = start_task(tmp_path, monkeypatch, owner_session_id=session_id)
    state.update(
        _current_turn_id=1, _current_turn_uid="turn", _turn_token="old",
        _turn_in_flight=True, _current_user_text="work",
        turns=[{"turn_id": 1, "turn_uid": "turn", "status": "pending"}],
    )
    background_delivery.register_background_delivery(state, task.task_id)
    app = FastAPI()
    routes_runtime.register_runtime_routes(app, ctx)
    try:
        response = TestClient(app).post(f"/api/sessions/{session_id}/cancel")

        assert response.status_code == 200
        assert task.cancellation_event.is_set()
        assert state["_background_task_receipts"][task.task_id]["status"] == "cancelled"
    finally:
        registry.cancel_task(task.task_id)
        task.thread.join(2)
        registry.reset_for_tests()


def test_failed_turn_cleanup_stops_its_worker(tmp_path, monkeypatch):
    task = start_task(tmp_path, monkeypatch)
    state = {
        "_current_turn_id": 1, "_turn_token": "old", "_current_user_text": "work",
    }
    background_delivery.register_background_delivery(state, task.task_id)
    try:
        stream_state._cleanup_chat_stream_state(state, turn_finished=True)

        assert state["_turn_token"] != "old"
        assert task.cancellation_event.is_set()
        assert state["_background_task_receipts"][task.task_id]["status"] == "cancelled"
    finally:
        registry.cancel_task(task.task_id)
        task.thread.join(2)
        registry.reset_for_tests()


def test_turn_end_preserves_paused_explicit_continuation(tmp_path, monkeypatch):
    registry.reset_for_tests()
    monkeypatch.setattr(registry, "_new_output_file", lambda _task_id: tmp_path / "task.log")
    task = registry.register_paused(
        "general", "work",
        IncompleteTask("unfinished", lambda _decision: "done", 2, accepts_decision=True),
        task_id="bg-paused",
    )
    state = {"_current_turn_id": 1, "_turn_token": "turn", "_current_user_text": "work"}
    background_delivery.register_background_delivery(state, task.task_id)
    try:
        assert background_delivery.cancel_running_background(state) == []
        assert task.status == "paused"
        resumed = registry.await_task(
            task.task_id, block_until_ms=1000,
            continuation={"checkpoint_iterations": 2, "progress": "read source",
                          "remaining_work": "finish"},
        )
        assert resumed["status"] == "completed"
        assert resumed["result"] == "done"
    finally:
        registry.cancel_task(task.task_id)
        if task.thread:
            task.thread.join(2)
        registry.reset_for_tests()


def test_task_cannot_be_awaited_from_another_session(tmp_path, monkeypatch):
    registry.reset_for_tests()
    monkeypatch.setattr(registry, "_new_output_file", lambda _task_id: tmp_path / "task.log")
    task = registry.register_paused(
        "general", "work", IncompleteTask("unfinished", lambda: "done", 1),
        task_id="task-owned", owner_session_id="owner",
    )
    try:
        result = json.loads(subagents.dispatch_await_task(
            {"task_id": task.task_id}, {"session_id": "other"},
        ))
        assert result == {"ok": False, "error": "task belongs to a different session"}
        assert task.status == "paused"
    finally:
        registry.cancel_task(task.task_id)
        registry.reset_for_tests()
