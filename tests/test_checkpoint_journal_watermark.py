"""Snapshot watermarks retain journal writes that race with staging."""

from __future__ import annotations

from copy import deepcopy

from tars.server import postgres_checkpoint, session_store


def test_database_journal_tail_replays_across_snapshot(tmp_path, monkeypatch):
    session_id = "session"
    state = {
        "session_id": session_id, "_current_turn_id": 1, "_pending_user_text": "before",
        "history": [], "turns": [],
    }
    journal = []
    compacted = []

    def append(_session_id, _generation, record):
        journal.append(deepcopy(record))

    def records(_session_id, generation, *, include_previous=False):
        generations = {generation, generation - 1} if include_previous else {generation}
        return [deepcopy(record) for record in journal
                if record["snapshot_generation"] in generations]

    def compact(_session_id, generation, _state, snapshot_sequence):
        compacted.append((generation, snapshot_sequence))
        journal[:] = [record for record in journal
                      if (record["snapshot_generation"] >= generation - 1
                          and (record["snapshot_generation"] != generation - 1
                               or record["journal_sequence"] > snapshot_sequence))]

    monkeypatch.setattr(postgres_checkpoint, "enabled", lambda: True)
    monkeypatch.setattr(postgres_checkpoint, "append", append)
    monkeypatch.setattr(postgres_checkpoint, "records", records)
    monkeypatch.setattr(postgres_checkpoint, "compact", compact)
    session_store.save_session(working_dir=str(tmp_path), session_id=session_id, state=state)

    original_stage = session_store.stage_session_snapshot

    def stage_with_journal(path, pending, generation, snapshot):
        result = original_stage(path, pending, generation, snapshot)
        for index in range(3):
            state["_pending_user_text"] = f"after-{index}"
            session_store.append_session_checkpoint_journal(
                working_dir=str(tmp_path), session_id=session_id, state=state,
                event={"kind": "turn_progress", "turn_id": 1},
            )
        return result

    monkeypatch.setattr(session_store, "stage_session_snapshot", stage_with_journal)
    session_store.save_session(working_dir=str(tmp_path), session_id=session_id, state=state)
    assert compacted[-1] == (2, 0)
    assert len(journal) == 3
    monkeypatch.setattr(session_store, "stage_session_snapshot", original_stage)
    assert session_store.load_session(working_dir=str(tmp_path), session_id=session_id)[
        "_pending_user_text"
    ] == "after-2"

    session_store.save_session(working_dir=str(tmp_path), session_id=session_id, state=state)
    assert compacted[-1] == (3, 3)
    assert journal == []
    assert session_store.load_session(working_dir=str(tmp_path), session_id=session_id)[
        "_pending_user_text"
    ] == "after-2"
