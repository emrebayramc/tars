"""Cancellation and database errors must not strand session state."""

from __future__ import annotations

import json

import pytest

from tars.server import (
    postgres_checkpoint,
)
from tars.server.server_context import ServerContext, get_or_create_state
from tars.server.session_recovery import reconcile_persisted_sessions
from tars.server.session_store import (
    session_path,
)


def test_failed_pending_deletion_does_not_block_unrelated_startup_recovery(
    tmp_path, monkeypatch,
):
    ctx = ServerContext(working_dir=str(tmp_path), tracer=None)
    failed_path = session_path(working_dir=str(tmp_path), session_id="a-pending")
    failed_path.parent.mkdir(parents=True)
    tombstone = failed_path.with_name(f"{failed_path.name}.deleting.crash")
    tombstone.write_text('{"session_id":"a-pending","user_id":"local"}')
    healthy_id = "b-healthy"
    healthy_state = {"session_id": healthy_id, "user_id": "local"}
    healthy_path = session_path(working_dir=str(tmp_path), session_id=healthy_id)
    healthy_path.write_text(json.dumps(healthy_state))
    monkeypatch.setattr(postgres_checkpoint, "enabled", lambda: True)
    monkeypatch.setattr("tars.server.session_recovery._load_session", lambda **kwargs: healthy_state)

    def fail_delete(session_id):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(postgres_checkpoint, "delete", fail_delete)
    counts = reconcile_persisted_sessions(ctx)

    assert counts["failed"] >= 1
    assert ctx.sessions[healthy_id]["session_id"] == healthy_id
    assert tombstone.exists()
    with pytest.raises(RuntimeError, match="deletion is pending"):
        get_or_create_state(ctx, sid="a-pending", user_id="local")
