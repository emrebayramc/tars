from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from tars.agentic.subagents.runner import _isolated_subagent_state
from tars.server.remote_tool_inbox import (
    clear_pending_tool_calls,
    record_outbox_dispatch,
    reset_result_broker,
    store_inbox_results,
)
from tars.server.remote_tool_lease import claim_remote_tool_leases
from tars.server.remote_tool_lease_journal import commit_remote_tool_lease_change
from tars.server.session_observation_compaction import compact_historical_observations
from tars.server.session_store import load_session, save_session


def observation(call_id, timestamp, *, content="output", reason="stale"):
    return {
        "observed_at": timestamp,
        "origin": {"turn_id": "old", "call_id": call_id},
        "result": {"tool_call_id": call_id, "content": content},
        "reason": reason,
    }


def test_load_compacts_duplicate_observations_and_preserves_pending_results(tmp_path, monkeypatch):
    monkeypatch.delenv("TARS_CHECKPOINT_DATABASE_URL", raising=False)
    first = observation("old", 1)
    repeat = observation("old", 2)
    different = observation("old", 3, content="different")
    pending = observation("pending", 4)
    state = {
        "session_id": "session",
        "_objective_result_observations": [first, repeat, different, pending],
        "_tool_calls_pending": [[{"call_id": "pending"}]],
        "_tool_result_inbox": {
            "turn_id": 1,
            "by_call_id": {
                "old": deepcopy(first["result"]),
                "pending": deepcopy(pending["result"]),
                "unobserved": {"tool_call_id": "unobserved", "content": "keep"},
            },
        },
    }
    save_session(working_dir=str(tmp_path), session_id="session", state=state)

    restored = load_session(working_dir=str(tmp_path), session_id="session")

    observations = restored["_objective_result_observations"]
    assert observations == [
        {**first, "_reobserved_at": [2]}, different, pending,
    ]
    assert set(restored["_tool_result_inbox"]["by_call_id"]) == {"pending", "unobserved"}
    compact_historical_observations(restored)
    assert restored["_objective_result_observations"] == observations




def test_inflight_inbox_is_never_pruned():
    saved = observation("old", 1)
    state = {
        "_turn_in_flight": True,
        "_objective_result_observations": [saved],
        "_tool_result_inbox": {"by_call_id": {"old": deepcopy(saved["result"])}},
    }

    compact_historical_observations(state)

    assert state["_tool_result_inbox"]["by_call_id"]["old"] == saved["result"]




def test_delegated_drain_cannot_discard_a_concurrent_result():
    removing_bucket = threading.Event()
    release_bucket = threading.Event()
    store_started = threading.Event()
    store_finished = threading.Event()

    class PausedInbox(dict):
        def pop(self, key, *args):
            if key == "by_call_id":
                removing_bucket.set()
                assert release_bucket.wait(2)
            return super().pop(key, *args)

    parent = {
        "session_id": "concurrent-session",
        "_remote_execution_required": True,
        "_objective_storage_provider": lambda: None,
        "_tool_calls_pending": [[{"call_id": "first"}, {"call_id": "second"}]],
        "_tool_result_inbox": PausedInbox(by_call_id={
            "first": {"tool_call_id": "first", "content": "first"},
        }),
    }
    child = _isolated_subagent_state(parent, ".", {})
    second = {"tool_call_id": "second", "content": "second"}

    from tars.server.remote_tool_inbox import drain_inbox_results

    def store_second():
        store_started.set()
        try:
            return store_inbox_results(parent, [second], turn_id=1)
        finally:
            store_finished.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        drain = executor.submit(drain_inbox_results, child, ["first"])
        assert removing_bucket.wait(2)
        store = executor.submit(store_second)
        try:
            assert store_started.wait(2)
            assert not store_finished.wait(0.1)
        finally:
            release_bucket.set()
        assert drain.result(timeout=2) == [{"tool_call_id": "first", "content": "first"}]
        assert store.result(timeout=2) == [second]

    assert parent["_tool_result_inbox"]["by_call_id"]["second"] == second




@pytest.mark.parametrize("existing", [False, True])
def test_failed_dispatch_preserves_only_preexisting_pending_batch(existing):
    batch = [{"call_id": "first", "name": "Read", "args": {"path": "source"}}]
    state = {
        "session_id": f"failed-dispatch-{existing}",
        "_remote_execution_required": True,
        "_objective_storage_provider": lambda: None,
        "_tool_calls_pending": [batch] if existing else [],
    }
    reset_result_broker(state)

    def fail_journal(_event):
        raise OSError("journal unavailable")

    state["_session_journal"] = fail_journal
    with pytest.raises(OSError, match="journal unavailable"):
        record_outbox_dispatch(state, batch, turn_id=1, deadline_s=30)

    assert state["_tool_calls_pending"] == ([batch] if existing else [])




def test_failed_dispatch_is_not_leaseable_before_journal_acknowledgement():
    journal_started = threading.Event()
    release_journal = threading.Event()
    claim_started = threading.Event()
    claim_finished = threading.Event()
    state = {
        "session_id": "uncommitted-dispatch",
        "_current_turn_id": 1,
        "_remote_execution_required": True,
        "_objective_storage_provider": lambda: None,
        "_tool_calls_pending": [],
    }
    reset_result_broker(state)
    batch = [{"call_id": "first", "name": "Read", "args": {"path": "source"}}]

    def fail_journal(_event):
        journal_started.set()
        assert release_journal.wait(2)
        raise OSError("journal unavailable")

    def claim():
        claim_started.set()
        try:
            return commit_remote_tool_lease_change(
                state, session_id=state["session_id"], turn_id=1,
                requested_call_ids=["first"], kind="remote_tool_leases", live=lambda: True,
                change=lambda: claim_remote_tool_leases(
                    state, turn_id=1, call_ids=["first"], executor_id="executor",
                ),
            )
        finally:
            claim_finished.set()

    state["_session_journal"] = fail_journal
    with ThreadPoolExecutor(max_workers=2) as executor:
        dispatch = executor.submit(
            record_outbox_dispatch, state, batch, turn_id=1, deadline_s=30,
        )
        assert journal_started.wait(2)
        lease = executor.submit(claim)
        try:
            assert claim_started.wait(2)
            assert not claim_finished.wait(0.1)
        finally:
            release_journal.set()
        with pytest.raises(OSError, match="journal unavailable"):
            dispatch.result(timeout=2)
        granted, _busy = lease.result(timeout=2)

    assert granted == {}
    assert state["_tool_calls_pending"] == []




def test_discarding_pending_calls_clears_shared_child_reference():
    state = {
        "session_id": "discard-pending",
        "_remote_execution_required": True,
        "_objective_storage_provider": lambda: None,
        "_tool_calls_pending": [[{"call_id": "first"}]],
    }
    child = _isolated_subagent_state(state, ".", {})

    clear_pending_tool_calls(state, discard=True)

    assert "_tool_calls_pending" not in state
    assert child["_tool_calls_pending"] == []
