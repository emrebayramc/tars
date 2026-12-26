"""Shared cleanup for deleting persisted and live TARS sessions."""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path
from uuid import uuid4

from tars.chat_text import uploads_dir
from tars.server import postgres_checkpoint
from tars.server.server_context import ServerContext
from tars.server.session_checkpoint import checkpoint_journal_path
from tars.server.session_listing import (
    invalidate_session_list_cache,
    remove_session_listing_sidecar,
)
from tars.server.session_store import session_path, session_save_lock
from tars.server.session_store_helpers import sessions_dir
from tars.server.turn_cancellation import revoke_interrupted_execution, stop_interrupted_work

_log = logging.getLogger("tars.server.session_deletion")


def delete_session_data(ctx: ServerContext, session_id: str, state: dict) -> None:
    with session_save_lock(session_id):
        _delete_session_data(ctx, session_id, state)


def pending_session_deletion_state(ctx: ServerContext, session_id: str) -> dict | None:
    path = session_path(working_dir=ctx.working_dir, session_id=session_id)
    for tombstone in sorted(path.parent.glob(f"{path.name}.deleting.*")):
        state = json.loads(tombstone.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    return None


def has_pending_session_deletion(ctx: ServerContext, session_id: str) -> bool:
    path = session_path(working_dir=ctx.working_dir, session_id=session_id)
    return (
        next(path.parent.glob(f"{path.name}.deleting.*"), None) is not None
        or next(
            path.parent.glob(f"{checkpoint_journal_path(path).name}.deleting.*"), None
        ) is not None
    )


def recover_pending_session_deletions(ctx: ServerContext) -> int:
    folder = sessions_dir(working_dir=ctx.working_dir)
    session_ids = {
        tombstone.name.split(".json.deleting.", 1)[0]
        for tombstone in folder.glob("*.json.deleting.*")
    }
    session_ids.update(
        tombstone.name.split(".checkpoint.jsonl.deleting.", 1)[0]
        for tombstone in folder.glob("*.checkpoint.jsonl.deleting.*")
    )
    failed = 0
    for session_id in sorted(session_ids):
        try:
            with session_save_lock(session_id):
                path = session_path(working_dir=ctx.working_dir, session_id=session_id)
                if path.exists():
                    continue
                state = pending_session_deletion_state(ctx, session_id) or {}
                _delete_session_data(ctx, session_id, state)
        except Exception:
            failed += 1
            _log.exception("reconcile: pending deletion failed for %s", session_id)
    return failed


def _delete_session_data(ctx: ServerContext, session_id: str, state: dict) -> None:
    from tars.llm_request_store import request_store_path

    path = session_path(working_dir=ctx.working_dir, session_id=session_id)
    live_state = ctx.sessions.get(session_id)
    request_store = request_store_path(path)
    uploads_root = os.path.realpath(str(uploads_dir()))
    uploads_candidate = os.path.realpath(os.path.join(uploads_root, path.stem))
    if not uploads_candidate.startswith(uploads_root + os.sep):
        raise RuntimeError("Invalid session uploads path")
    uploads = Path(uploads_candidate)
    previous_tombstones = (
        [*path.parent.glob(f"{path.name}.deleting.*"),
         *path.parent.glob(f"{checkpoint_journal_path(path).name}.deleting.*"),
         *path.parent.glob(f"{request_store.name}.deleting.*"),
         *uploads.parent.glob(f"{uploads.name}.deleting.*")]
        if not path.exists() else []
    )
    staged: list[tuple[Path | None, Path]] = []
    try:
        if not path.exists() and not any(
            tombstone.name.startswith(f"{path.name}.deleting.")
            for tombstone in previous_tombstones
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            marker = path.with_name(f"{path.name}.deleting.{uuid4().hex}")
            temporary_marker = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
            try:
                temporary_marker.write_text(
                    json.dumps({
                        "session_id": session_id,
                        "user_id": state.get("user_id"),
                        "working_dir": state.get("working_dir"),
                    }),
                    encoding="utf-8",
                )
                temporary_marker.replace(marker)
            except Exception:
                temporary_marker.unlink(missing_ok=True)
                raise
            staged.append((None, marker))
        for source in (path, checkpoint_journal_path(path), request_store, uploads):
            if source.exists():
                tombstone = source.with_name(f"{source.name}.deleting.{uuid4().hex}")
                source.replace(tombstone)
                staged.append((source, tombstone))
        if postgres_checkpoint.enabled():
            postgres_checkpoint.delete(session_id)
    except Exception:
        for source, tombstone in reversed(staged):
            if source is None:
                tombstone.unlink()
            else:
                tombstone.replace(source)
        raise

    if live_state is not None:
        live_state["_session_deleted"] = True
        stop_interrupted_work(live_state, revoke_interrupted_execution(live_state))
    from tars.agentic.integrations.local_browser import close_browser_session

    close_browser_session(session_id)
    ctx.sessions.pop(session_id, None)
    ctx.locks.pop(session_id, None)
    invalidate_session_list_cache()
    remove_session_listing_sidecar(path)
    tombstones = [*previous_tombstones, *(item[1] for item in staged)]
    tombstones.sort(key=lambda tombstone: tombstone.name.startswith(f"{path.name}.deleting."))
    for tombstone in tombstones:
        if tombstone.is_dir():
            shutil.rmtree(tombstone)
        else:
            tombstone.unlink()
