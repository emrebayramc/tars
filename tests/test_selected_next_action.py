from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from tars.agentic.objective.objective_interpretation_recovery import interpretation_recovery_context
from tars.agentic.objective.objective_selected_action import selected_action_operation
from tars.server import server

ACTION = "Add deduplication and scheduled scores-only execution, keeping signals disabled."


def selection(state, *, action=ACTION, source="turn"):
    state["_current_turn_id"] = 2
    state["_current_turn_uid"] = "next"
    state["_session_model"] = "azure/test-deployment"
    state["turns"] = [{"turn_uid": "turn", "status": "completed"}]
    state["history"].append({
        "role": "assistant", "turn_uid": "turn",
        "content": f"Completed.\n\nNext action: {ACTION}",
        "extras": {"next_action": {"kind": "execute", "scope": "continuation", "text": ACTION}},
    })
    state["history"].append({
        "role": "user", "turn_uid": "next", "content": action,
        "extras": {"selected_next_action_source": json.dumps({
            "turn_uid": source, "scope": "continuation",
        })},
    })


def test_selected_action_checkpoint_recovery_revalidates_the_source(live):
    state, storage, _ = live
    selection(state)
    tree = storage.runtime("session").intake("next", ACTION)
    item = next(item for item in tree.interpretations.values() if item.source.turn_id == "next")
    operation, _ = selected_action_operation(state, tree, item, "next")

    assert interpretation_recovery_context(state, tree, operation).source_turn_id == "next"
    state["history"][-2]["content"] = "Next action: something else"
    with pytest.raises(ValueError):
        interpretation_recovery_context(state, tree, operation)


def test_selected_action_after_completed_root_creates_and_selects_successor(live, monkeypatch):
    from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state

    state, storage, _ = live
    selection(state)
    tree = storage.runtime("session").intake("next", ACTION)
    tree.nodes["root"].status = "completed"
    tree.nodes["root"].constraints = ["Keep routing and signals disabled."]
    tree.active_node_id = None
    monkeypatch.setattr(
        "tars.agentic.objective.objective_local_constraints.pending_local_scope",
        lambda _tree, _root: ["Do not edit files during the completed handover."],
    )
    item = next(item for item in tree.interpretations.values() if item.source.turn_id == "next")
    operation, _ = selected_action_operation(state, tree, item, "next")
    result = reduce_objective_state(tree, operation, ValidationContext(
        source_turn_id="next", authorized_user_turn_ids=frozenset({"next"}),
    ))
    assert result.status == "applied"
    assert result.state.focused_root_id != "root"
    assert result.state.nodes[result.state.focused_root_id].outcome == tree.nodes["root"].outcome
    assert result.state.nodes[result.state.active_node_id].outcome == ACTION
    assert result.state.nodes[result.state.active_node_id].parent_id == result.state.focused_root_id
    assert "Keep routing and signals disabled." in result.state.nodes[
        result.state.focused_root_id
    ].constraints
    assert "Do not edit files during the completed handover." not in result.state.nodes[
        result.state.active_node_id
    ].constraints


def test_stream_rejects_stale_selection_before_recording_turn(live, monkeypatch, tmp_path):
    state, storage, _ = live
    state["turns"] = [{"turn_uid": "turn", "status": "completed"}]
    state["history"].append({
        "role": "assistant", "turn_uid": "turn", "content": f"Next action: {ACTION}",
    })

    def get_state(ctx, **kwargs):
        ctx.locks.setdefault("session", asyncio.Lock())
        return "session", state, False

    monkeypatch.delenv("TARS_USER_KEYS", raising=False)
    monkeypatch.delenv("TARS_API_KEY", raising=False)
    monkeypatch.setattr("tars.agentic.objective.objective_storage.objective_storage", lambda: None)
    monkeypatch.setattr(server, "get_or_create_state", get_state)
    client = TestClient(
        server.make_app(working_dir=str(tmp_path)), base_url="http://127.0.0.1",
    )
    result = client.post("/api/chat/stream", data={
        "session_id": "session", "message": "Different action",
        "selected_next_action_source": "turn",
    })
    assert result.status_code == 400
    assert len(state["history"]) == 2
    assert storage.store.load("session").revision == 2


def test_stream_selection_does_not_approve_pending_tool(live, monkeypatch, tmp_path):
    state, storage, _ = live
    state["turns"] = [{"turn_uid": "turn", "status": "completed"}]
    state["history"].append({
        "role": "assistant", "turn_uid": "turn", "content": "Next action: confirm",
    })
    state["pending_tool"] = {"id": "call", "name": "Shell"}

    def get_state(ctx, **kwargs):
        ctx.locks.setdefault("session", asyncio.Lock())
        return "session", state, False

    monkeypatch.delenv("TARS_USER_KEYS", raising=False)
    monkeypatch.delenv("TARS_API_KEY", raising=False)
    monkeypatch.setattr("tars.agentic.objective.objective_storage.objective_storage", lambda: None)
    monkeypatch.setattr(server, "get_or_create_state", get_state)
    client = TestClient(
        server.make_app(working_dir=str(tmp_path)), base_url="http://127.0.0.1",
    )
    result = client.post("/api/chat/stream", data={
        "session_id": "session", "message": "confirm", "selected_next_action_source": "turn",
    })
    assert result.status_code == 400
    assert state["pending_tool"]["id"] == "call"
    assert storage.store.load("session").revision == 2
