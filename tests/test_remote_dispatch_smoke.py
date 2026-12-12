from __future__ import annotations

import json
import queue

import pytest

from tars.agentic.tools.remote_tool_bridge import (
    RemoteToolResultsDeadlineExceededError,
    _wait_remote_tool_results,
)
from tars.server.remote_tool_inbox import ensure_result_broker, record_outbox_dispatch
from tars.server.server_context import ServerContext, attach_session_checkpoint
from tars.server.session_store import (
    append_session_checkpoint_journal,
    load_session,
    save_session,
    session_path,
)
from tars.server.stream_state import _pending_tool_events


def _pending_state() -> dict:
    return {
        "_current_turn_id": 7,
        "_turn_token": "turn-token",
        "_tool_calls_pending": [
            [{"call_id": "call-web", "name": "WebSearch", "args": {"query": "docs"}}]
        ],
        "_tool_result_queue": queue.Queue(),
        "history": [],
        "turns": [{"turn_id": 7, "status": "pending"}],
    }


def test_remote_receipt_deadline_identifies_unacknowledged_dispatch() -> None:
    state = _pending_state()
    batch = [{"call_id": "call-web", "name": "Shell", "args": {"command": "sleep 900"}}]
    record_outbox_dispatch(state, batch, turn_id=7, deadline_s=915)

    with pytest.raises(RemoteToolResultsDeadlineExceededError) as raised:
        _wait_remote_tool_results(
            state["_tool_result_queue"], state, turn_ref="turn-token",
            deadline_s=915, receipt_deadline_s=0, expected_call_ids=["call-web"],
        )

    assert raised.value.missing_call_ids == ("call-web",)
    assert raised.value.classification == "no_execution_receipt"
    assert state["_remote_tool_execution_by_turn"]["7"]["calls"]["call-web"][
        "status"
    ] == "execution_unknown"




def test_checkpoint_restores_pending_remote_tool_result(tmp_path, monkeypatch) -> None:
    state = {"session_id": "checkpoint-session", "working_dir": str(tmp_path), "history": [], "turns": []}
    save_session(working_dir=str(tmp_path), session_id="checkpoint-session", state=state)
    state.update(_pending_state())
    state["_turn_in_flight"] = True
    append_session_checkpoint_journal(
        working_dir=str(tmp_path), session_id="checkpoint-session", state=state,
        event={"kind": "remote_dispatch"},
    )
    pending = load_session(working_dir=str(tmp_path), session_id="checkpoint-session")
    delivered: set[str] = set()
    first_events = _pending_tool_events(pending, delivered_tool_call_ids=delivered)
    assert len(first_events) == 1
    assert json.loads(first_events[0]["data"]) == {
        "batch": state["_tool_calls_pending"][0], "turn_id": 7,
    }
    assert delivered == {"call-web"}
    assert _pending_tool_events(pending, delivered_tool_call_ids=delivered) == []
    assert _pending_tool_events(pending, delivered_tool_call_ids=set()) == first_events

    state = pending
    result = {"tool_call_id": "call-web", "content": "restored result"}
    state["_tool_result_inbox"] = {"turn_id": 7, "by_call_id": {"call-web": result}}
    append_session_checkpoint_journal(
        working_dir=str(tmp_path), session_id="checkpoint-session", state=state,
        event={"kind": "remote_results", "results": [result]},
    )

    restored = load_session(working_dir=str(tmp_path), session_id="checkpoint-session")
    assert restored["_tool_calls_pending"] == state["_tool_calls_pending"]
    assert restored["_turn_in_flight"] is True
    assert ensure_result_broker(restored).wait_for(["call-web"], timeout=0) == [result]
    _assert_stale_checkpoint_cannot_replace_live_session(tmp_path, monkeypatch)


def _assert_stale_checkpoint_cannot_replace_live_session(tmp_path, monkeypatch) -> None:
    session_id = "authority-session"
    old = {
        "session_id": session_id, "working_dir": str(tmp_path), "title": "original",
        "_session_persistence_binding": {"allowed": True},
    }
    save_session(working_dir=str(tmp_path), session_id=session_id, state=old)
    assert "_session_persistence_binding" not in load_session(
        working_dir=str(tmp_path), session_id=session_id,
    )
    context = ServerContext(working_dir=str(tmp_path), tracer=None)
    context.sessions[session_id] = old
    attach_session_checkpoint(context, session_id, old)
    path = session_path(working_dir=str(tmp_path), session_id=session_id)
    before = path.read_bytes()
    copied = dict(old)
    copied["title"] = "unauthorized copy"
    save_session(working_dir=str(tmp_path), session_id=session_id, state=copied)
    assert path.read_bytes() == before
    assert "_session_persistence_binding" not in load_session(
        working_dir=str(tmp_path), session_id=session_id,
    )
