from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tars.agentic.objective.objective_result_fence import (
    call_model_with_origin,
    capture_origin,
    promote_results,
    record_tool_evidence_and_checkpoint,
    require_origin,
)
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_tool import execute_objective_update
from tars.server.remote_tool_inbox import (
    accept_tool_results,
    ensure_result_broker,
    record_outbox_dispatch,
)
from tars.server.session_checkpoint import append_checkpoint_journal, replay_checkpoint_journal
from tests.helpers import focus


def test_model_and_terminal_reject_authority_change(live):
    state, storage, _ = live
    origin = capture_origin(state, "model")
    require_origin(state, origin)
    state["_objective_model_origin"] = origin

    def model(state, **kwargs):
        execute_objective_update(focus(2), state, "change")
        return SimpleNamespace(output="done")

    with pytest.raises(ObjectiveRuntimeError, match="older objective"):
        call_model_with_origin(model, state)
    assert state["_objective_result_observations"][0]["result"]["content"] == "done"
    with pytest.raises(ObjectiveRuntimeError):
        require_origin(state, origin)
    with pytest.raises(ObjectiveRuntimeError):
        require_origin(state, None)
    assert storage.store.load("session").revision == 3


def test_restart_receipt_is_preserved_without_promotion_or_replay(live, tmp_path):
    import threading

    state, storage, _ = live
    path = tmp_path / "session.json"
    path.write_text("{}")
    lock = threading.Lock()
    state["_session_journal"] = lambda event: append_checkpoint_journal(
        session_file=path, session_id="session", state=state, event=event, save_lock=lock,
    )
    record_outbox_dispatch(
        state, [{"call_id": "read", "name": "Read", "args": {"path": "README.md"}}],
        turn_id=1, deadline_s=60,
    )
    execute_objective_update(focus(2), state, "change")
    restored = {
        "session_id": "session", "history": deepcopy(state["history"]),
        "_objective_storage_provider": lambda: storage,
    }
    replay_checkpoint_journal(session_file=path, session_id="session", state=restored)
    raw = {"tool_call_id": "read", "role": "tool", "content": "old file content"}
    accepted, reason = accept_tool_results(restored, [raw], turn_id=1)
    assert reason is None and accepted[0]["objective_stale"]
    assert restored["_objective_result_observations"][0]["result"] == raw
    assert ensure_result_broker(restored).wait_for(["read"], timeout=0)[0]["objective_stale"]
    record_tool_evidence_and_checkpoint(
        restored, iteration=1, batch=[("read", "Read", {"path": "README.md"})],
        tool_results=accepted,
    )
    assert not restored["_turn_function_chain"]
    assert storage.store.load("session").revision == 3


def test_missing_origin_and_pending_intake_fail_closed(live):
    state, storage, _ = live
    raw = {"tool_call_id": "missing", "content": "success"}
    assert promote_results(state, [("missing", "Shell", {})], [raw])[0]["objective_stale"]
    origin = capture_origin(state, "call")
    storage.runtime("session").intake("next", "change direction")
    with pytest.raises(ObjectiveRuntimeError, match="resolved intake"):
        require_origin(state, origin)


def test_legacy_and_empty_results_are_unchanged():
    state = {"_objective_storage_provider": lambda: None}
    model = Mock(return_value=SimpleNamespace(output="done"))
    assert call_model_with_origin(model, state).output == "done"
    assert promote_results(state, [], []) == []
