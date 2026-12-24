"""Session JSON persistence under `<working_dir>/<TARS_UI_SESSIONS_DIR>`."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tars.agentic.context.session_summary import _SESSION_HISTORY_GUARD
from tars.server import postgres_checkpoint
from tars.server.auth import LOCAL_USER_ID
from tars.server.repository_context import (
    apply_repository_context,
    canonical_repository_path,
    repository_id_for_path,
)
from tars.server.session_checkpoint import (
    append_checkpoint_journal,
    cancel_checkpoint,
    checkpoint_generation,
    checkpoint_journal_path,
    checkpoint_journal_sequence,
    replay_checkpoint_journal,
    schedule_checkpoint,
)
from tars.server.session_helpers import (
    _rehydrate_in_flight_chain,
    normalize_loaded_session_defaults,
)
from tars.server.session_listing import (
    refresh_session_listing_sidecar,
)
from tars.server.session_persisted_fields import SESSION_PERSISTED_FIELDS
from tars.server.session_snapshot_staging import stage_session_snapshot
from tars.server.session_store_helpers import (
    default_legacy_user_id as _default_legacy_user_id,
)
from tars.server.session_store_helpers import (
    drop_legacy_question_cards as _drop_legacy_question_cards,
)
from tars.server.session_store_helpers import (
    session_path,
)
from tars.server.session_store_save_retry import defer_session_save_retry

_log = logging.getLogger(__name__)



def session_public_state(state: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    summary_keys = {"history", "_session_summary", "_summary_msg_count"}
    with _SESSION_HISTORY_GUARD:
        for key in summary_keys:
            if key in state:
                out[key] = deepcopy(state[key])
    from tars.agentic.usage.usage_state import USAGE_STATE_KEYS, snapshot_usage_state
    from tars.server.remote_tool_inbox_state import REMOTE_TOOL_STATE_KEYS, snapshot_remote_tool_state

    remote_state = snapshot_remote_tool_state(state)
    usage_state = snapshot_usage_state(state)
    for k in SESSION_PERSISTED_FIELDS - summary_keys:
        if k in USAGE_STATE_KEYS:
            if k in usage_state:
                out[k] = usage_state[k]
        elif k in REMOTE_TOOL_STATE_KEYS:
            if k in remote_state:
                out[k] = remote_state[k]
        elif k in state:
            out[k] = deepcopy(state[k])
    from tars.agentic.objective.objective_result_fence import safe_observations, safe_origin

    if "_objective_result_origins" in out:
        out["_objective_result_origins"] = {
            key: safe_origin(origin) for key, origin in out["_objective_result_origins"].items()
        }
    if "_objective_result_observations" in out:
        out["_objective_result_observations"] = safe_observations(
            out["_objective_result_observations"]
        )
    _drop_legacy_question_cards(out)
    out["export_type"] = "tars_session"
    atts = state.get("attachments") or []
    if isinstance(atts, list) and atts:
        out["attachments"] = [
            {"path": a.get("path", ""), "mime": a.get("mime", "")}
            for a in atts
            if isinstance(a, dict)
        ]
    return out


def session_owner(state: dict[str, Any]) -> str:
    """Owner user_id for an already-loaded session.

    `load_session` migrates pre-existing on-disk sessions by stamping
    `user_id` from `_default_legacy_user_id`. So by the time a session is
    in memory it already has `user_id` set. This getter only falls back
    to `LOCAL_USER_ID` for in-test state dicts constructed without going
    through `load_session`.
    """
    value = state.get("user_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return LOCAL_USER_ID


def _normalize_workspace(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    return canonical_repository_path(text)


def session_matches_request(
    state: dict[str, Any],
    *,
    user_id: str,
    workspace_dir: str | None = None,
) -> bool:
    """True iff this session belongs to the requesting (user, repository).

    A configured repository identity lets explicitly mapped IDE and relay paths
    refer to the same repository. Unconfigured repositories retain the legacy
    path-hash identity, so cross-project session isolation is unchanged.
    """
    owner = session_owner(state)
    if user_id and owner != user_id:
        return False
    if workspace_dir is not None:
        norm_request = _normalize_workspace(workspace_dir)
        norm_session = _normalize_workspace(state.get("working_dir"))
        if norm_request is None or norm_session is None:
            return False
        return repository_id_for_path(norm_session) == repository_id_for_path(norm_request)
    return True


def append_session_checkpoint_journal(
    *,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
    event: dict[str, Any],
) -> bool:
    commit_allowed = _session_commit_allowed(state)
    with session_save_lock(session_id):
        if not commit_allowed():
            return False
        path = session_path(working_dir=working_dir, session_id=session_id)
        # A deferred snapshot predates this recovery event, even if no newer
        # full checkpoint has been scheduled yet. It must not rename and erase
        # the journal containing the accepted receipt.
        _save_revisions[path] = _save_revisions.get(path, 0) + 1
        sequence = append_checkpoint_journal(
            session_file=path,
            session_id=session_id,
            state=state,
            event=event,
            save_lock=session_save_lock(session_id),
        )
        from tars.agentic.pull_requests.pr_scope_persistence import apply_pr_scope_changes, pr_scope_event_changes

        if (changes := pr_scope_event_changes(event)) is not None:
            # Snapshotting must not advance past an event before its state is visible.
            apply_pr_scope_changes(state, changes)
        state["_checkpoint_journal_sequence"] = sequence
        return True


def load_session(*, working_dir: str, session_id: str) -> dict[str, Any]:
    """Read and project a snapshot without claiming authority to write it back."""
    p = session_path(working_dir=working_dir, session_id=session_id)
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("Invalid session file format")
    replay_checkpoint_journal(session_file=p, session_id=session_id, state=data)
    from tars.server.session_observation_compaction import compact_historical_observations
    compact_historical_observations(data)
    _rehydrate_in_flight_chain(data)
    normalize_loaded_session_defaults(
        data,
        session_id=session_id,
        default_user_id=_default_legacy_user_id(),
    )
    return data


_SAVE_RENAME_MAX_ATTEMPTS = 5
_SAVE_RENAME_BACKOFF_SEC = 0.05

_save_locks: dict[str, Any] = {}
_snapshot_locks: dict[str, Any] = {}
_save_locks_guard = threading.Lock()
_save_revisions: dict[Path, int] = {}


@dataclass(frozen=True)
class _SessionPersistenceBinding:
    state: dict[str, Any]
    allowed: Callable[[], bool]
    checkpoint_allowed: Callable[[], bool] | None = None

    def __deepcopy__(self, memo: dict[int, Any]) -> _SessionPersistenceBinding:
        # This is runtime authority for the original state, not snapshot data.
        # Copying it must never rebind that authority to a cloned state graph.
        memo[id(self)] = self
        return self


def bind_session_persistence(
    state: dict[str, Any],
    allowed: Callable[[], bool],
    checkpoint_allowed: Callable[[], bool] | None = None,
) -> None:
    """Attach runtime authority, never a predicate supplied by imported session JSON."""
    state["_session_persistence_binding"] = _SessionPersistenceBinding(
        state, allowed, checkpoint_allowed,
    )


def _session_commit_allowed(
    state: dict[str, Any], *, checkpoint: bool = False,
) -> Callable[[], bool]:
    binding = state.get("_session_persistence_binding")

    def allowed() -> bool:
        if state.get("_session_deleted"):
            return False
        if isinstance(binding, _SessionPersistenceBinding):
            return (
                binding.state is state
                and binding.allowed()
                and (not checkpoint or binding.checkpoint_allowed is None
                     or binding.checkpoint_allowed())
            )
        # Unbound standalone persistence remains supported. JSON values and
        # arbitrary callables in the private key never become runtime authority.
        return True

    return allowed


@contextmanager
def session_persistence_authority(state: dict[str, Any]):
    """Guard exact live authority without exposing checkpoint/model callbacks.

    Objective reconciliation is allowed while remote dispatch is recovery-latched;
    it shares only replacement/deletion authority with session persistence.
    """
    sid = state.get("session_id") or state.get("id")
    with session_save_lock(str(sid or "")):
        yield _session_commit_allowed(state)()


def schedule_session_checkpoint(
    *,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
) -> None:
    key = (str(Path(working_dir).resolve()), session_id)
    commit_allowed = _session_commit_allowed(state, checkpoint=True)
    schedule_checkpoint(
        key=key,
        state=state,
        persist=lambda pending: _persist_session(
            working_dir=working_dir,
            session_id=session_id,
            state=pending,
            commit_allowed=commit_allowed,
            checkpoint_only=True,
        ),
    )


def flush_session_checkpoint(
    *,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
    staged: Callable[[dict[str, Any]], None] | None = None,
    publish: Callable[[], None] | None = None,
    expected_turn: tuple[Any, Any] | None = None,
) -> bool:
    live = _session_commit_allowed(state)

    def commit_allowed() -> bool:
        return live() and (
            expected_turn is None
            or (state.get("_current_turn_uid"), state.get("_turn_token")) == expected_turn
        )
    with session_save_lock(session_id):
        if not commit_allowed():
            return False
        cancel_checkpoint((str(Path(working_dir).resolve()), session_id))
    return _persist_session(
        working_dir=working_dir, session_id=session_id, state=state,
        commit_allowed=commit_allowed, staged=staged, publish=publish,
    )


def _defer_session_save_retry(
    *,
    tmp: Path,
    target: Path,
    session_id: str,
    commit_allowed: Callable[[], bool],
    on_commit: Callable[[], None],
) -> None:
    defer_session_save_retry(
        tmp=tmp,
        target=target,
        session_id=session_id,
        log=_log,
        save_lock=session_save_lock(session_id),
        commit_allowed=commit_allowed,
        on_commit=on_commit,
    )


def session_save_lock(session_id: str) -> Any:
    """Serialize live replacement/deletion with snapshot and deferred commits."""
    with _save_locks_guard:
        lk = _save_locks.get(session_id)
        if lk is None:
            lk = threading.RLock()
            _save_locks[session_id] = lk
        return lk


def _session_snapshot_lock(session_id: str) -> Any:
    with _save_locks_guard:
        return _snapshot_locks.setdefault(session_id, threading.RLock())


@contextmanager
def session_write_lock(session_id: str, *, blocking: bool = True):
    """Hold the snapshot lock, then the save lock, and yield whether both were taken.

    Every save takes them in this order. Code that saves while holding the save
    lock must use this instead of session_save_lock, or it can deadlock.
    """
    snapshot_lock = _session_snapshot_lock(session_id)
    if not snapshot_lock.acquire(blocking=blocking):
        yield False
        return
    try:
        save_lock = session_save_lock(session_id)
        if not save_lock.acquire(blocking=blocking):
            yield False
            return
        try:
            yield True
        finally:
            save_lock.release()
    finally:
        snapshot_lock.release()


def _persist_session(
    *,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
    commit_allowed: Callable[[], bool] | None = None,
    checkpoint_only: bool = False,
    staged: Callable[[dict[str, Any]], None] | None = None,
    publish: Callable[[], None] | None = None,
) -> bool:
    started = time.monotonic()
    with _session_snapshot_lock(session_id):
        acquired = time.monotonic()
        if acquired - started >= 1:
            _log.warning(
                "session snapshot lock slow sid=%s wait_ms=%.1f",
                session_id, (acquired - started) * 1000,
            )
        return _persist_session_serialized(
            working_dir=working_dir, session_id=session_id, state=state,
            commit_allowed=commit_allowed, checkpoint_only=checkpoint_only,
            staged=staged, publish=publish,
        )


def _persist_session_serialized(
    *,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
    commit_allowed: Callable[[], bool] | None = None,
    checkpoint_only: bool = False,
    staged: Callable[[dict[str, Any]], None] | None = None,
    publish: Callable[[], None] | None = None,
) -> bool:
    commit_allowed = commit_allowed or _session_commit_allowed(state)
    path = session_path(working_dir=working_dir, session_id=session_id)
    for _ in range(3):
        started = time.monotonic()
        with session_save_lock(session_id):
            if not commit_allowed() or (checkpoint_only and state.get("_turn_in_flight")):
                return False
            snapshot_source = state
            if staged is not None:
                snapshot_source = dict(state)
                staged(snapshot_source)
            session_working_dir = snapshot_source.get("working_dir")
            if isinstance(session_working_dir, str):
                apply_repository_context(snapshot_source, session_working_dir)
            snapshot_generation = checkpoint_generation(state) + 1
            snapshot_state = session_public_state(snapshot_source)
            snapshot_sequence = checkpoint_journal_sequence(state)
            snapshot_state["_checkpoint_journal_sequence"] = snapshot_sequence
        if time.monotonic() - started >= 1:
            _log.warning(
                "session snapshot preparation slow sid=%s elapsed_ms=%.1f",
                session_id, (time.monotonic() - started) * 1000,
            )
        temporary, persisted_state = stage_session_snapshot(
            path, state, snapshot_generation, lambda _state: snapshot_state,
        )
        with session_save_lock(session_id):
            if not commit_allowed() or (checkpoint_only and state.get("_turn_in_flight")):
                temporary.unlink(missing_ok=True)
                return False
            if checkpoint_generation(state) + 1 != snapshot_generation:
                temporary.unlink(missing_ok=True)
                continue
            revision = _save_revisions.get(path, 0) + 1
            _save_revisions[path] = revision

            def snapshot_allowed() -> bool:
                return _save_revisions.get(path) == revision and commit_allowed()

            def snapshot_committed() -> None:
                state["_checkpoint_generation"] = snapshot_generation
                state.pop("_last_session_save_error", None)
                if publish is not None:
                    publish()
                refresh_session_listing_sidecar(path, persisted_state)
                if checkpoint_journal_sequence(state) == snapshot_sequence:
                    try:
                        checkpoint_journal_path(path).unlink(missing_ok=True)
                    except OSError:
                        _log.warning(
                            "session save: could not remove covered checkpoint journal for %s; "
                            "snapshot sequence will fence old records",
                            session_id,
                            exc_info=True,
                        )

            def deferred_snapshot_committed() -> None:
                snapshot_committed()
                if postgres_checkpoint.enabled():
                    postgres_checkpoint.compact(
                        session_id, snapshot_generation, persisted_state, snapshot_sequence,
                    )

            for attempt in range(_SAVE_RENAME_MAX_ATTEMPTS):
                try:
                    temporary.replace(path)
                except PermissionError as exc:
                    if attempt == _SAVE_RENAME_MAX_ATTEMPTS - 1:
                        state["_last_session_save_error"] = f"PermissionError: {exc}"
                        if staged is not None:
                            temporary.unlink(missing_ok=True)
                            return False
                        _log.warning(
                            "session save: replace permission denied for %s after %d attempts; "
                            "deferring retry so the live turn can finish",
                            session_id, _SAVE_RENAME_MAX_ATTEMPTS,
                        )
                        _defer_session_save_retry(
                            tmp=temporary, target=path, session_id=session_id,
                            commit_allowed=snapshot_allowed,
                            on_commit=deferred_snapshot_committed,
                        )
                        return False
                    time.sleep(_SAVE_RENAME_BACKOFF_SEC * (2 ** attempt))
                    continue
                snapshot_committed()
                break
        # Admission has no new tool receipts to prune. Leave compaction to the
        # final save so a post-commit maintenance failure cannot reject admission.
        if staged is None and postgres_checkpoint.enabled():
            postgres_checkpoint.compact(
                session_id, snapshot_generation, persisted_state, snapshot_sequence,
            )
        return True
    raise RuntimeError(f"Session {session_id} changed during three snapshot attempts")


def save_session(
    *, working_dir: str, session_id: str, state: dict[str, Any],
    expected_turn: tuple[Any, Any] | None = None,
) -> bool:
    """Save a session; return false if this snapshot was skipped or deferred."""
    return flush_session_checkpoint(
        working_dir=working_dir,
        session_id=session_id,
        state=state,
        expected_turn=expected_turn,
    )


def save_staged_turn(
    *, working_dir: str, session_id: str, state: dict[str, Any],
    staged: Callable[[dict[str, Any]], None], publish: Callable[[], None],
    expected_turn: tuple[Any, Any],
) -> bool:
    """Publish the prepared turn only with its snapshot, never as a deferred retry."""
    return flush_session_checkpoint(
        working_dir=working_dir, session_id=session_id, state=state,
        staged=staged, publish=publish, expected_turn=expected_turn,
    )


# Compatibility re-exports for existing route and maintenance callers.
