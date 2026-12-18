from __future__ import annotations

import asyncio
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tars.execution_policy import ExecutionPolicy, bind_policy, freeze_startup_policy
from tars.server.approval_admission_recovery import (
    APPROVAL_STARTED_UID,
    UNSTARTED_APPROVAL,
    restore_unstarted_approval,
    unstarted_approval_uid,
)
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import _new_state, _now_utc
from tars.server.repository_context import (
    apply_repository_context,
    canonical_repository_path,
    resolved_workspace_path,
)
from tars.server.session_checkpoint import checkpoint_journal_sequence
from tars.server.session_store import (
    append_session_checkpoint_journal,
    bind_session_persistence,
    schedule_session_checkpoint,
    session_matches_request,
    session_save_lock,
)
from tars.server.session_store import (
    load_session as _load_session,
)
from tars.server.session_store import (
    save_session as _save_session,
)
from tars.server.session_store import (
    session_path as _session_path,
)
from tars.server.turn_journal import interrupt_open_turns

_CLIENT_SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

def is_client_session_id(session_id: str | None) -> bool:
    return bool(session_id and _CLIENT_SID_RE.fullmatch(session_id))


def _completed_startup_reconcile_event() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


@dataclass
class ServerContext:
    working_dir: str
    tracer: Any
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    session_update_events: dict[str, asyncio.Event] = field(default_factory=dict)
    session_event_logs: dict[str, Any] = field(default_factory=dict)
    auth: Any = None
    workspace_store: Any = None
    repository_preferences: Any = None
    objective_storage: Any = None
    objective_storage_error: str | None = None
    execution_policy: ExecutionPolicy = field(default_factory=freeze_startup_policy)
    _execution_policy_runtime: dict = field(default_factory=dict)
    startup_reconcile_complete: threading.Event = field(
        default_factory=_completed_startup_reconcile_event
    )
    startup_reconcile_condition: threading.Condition = field(
        default_factory=threading.Condition
    )
    startup_reconciled_ids: set[str] = field(default_factory=set)


def wait_for_startup_session(ctx: ServerContext, sid: str) -> None:
    with ctx.startup_reconcile_condition:
        ctx.startup_reconcile_condition.wait_for(
            lambda: sid in ctx.startup_reconciled_ids
            or ctx.startup_reconcile_complete.is_set()
        )


def mark_startup_session_ready(ctx: ServerContext, sid: str) -> None:
    with ctx.startup_reconcile_condition:
        ctx.startup_reconciled_ids.add(sid)
        ctx.startup_reconcile_condition.notify_all()


def request_user_id(request: Any, *, default: str = LOCAL_USER_ID) -> str:
    value = getattr(getattr(request, "state", None), "tars_user_id", None)
    if isinstance(value, str) and value.strip():
        return value
    return default


def request_workspace_dir(request: Any) -> str | None:
    params = getattr(request, "query_params", None)
    raw = ""
    if params is not None:
        raw = params.get("workspace_dir") or params.get("workspaceDir") or ""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return canonical_repository_path(text)


def signal_session_update(ctx: ServerContext, sid: str) -> None:
    event = ctx.session_update_events.get(sid)
    if event:
        event.set()


def attach_session_checkpoint(
    ctx: ServerContext, sid: str, state: dict[str, Any],
    *, execution_revoked: Callable[[], bool] | None = None,
) -> None:
    from tars.llm_request_capture import bind_request_capture

    bind_request_capture(state, _session_path(working_dir=ctx.working_dir, session_id=sid))
    # Lightweight test/embedding contexts predate the process policy fields.
    if not hasattr(ctx, "execution_policy"):
        ctx.execution_policy = freeze_startup_policy()
    if not hasattr(ctx, "_execution_policy_runtime"):
        ctx._execution_policy_runtime = {}

    def session_live() -> bool:
        return not state.get("_session_deleted") and ctx.sessions.get(sid) is state

    def turn_live() -> bool:
        return session_live() and (execution_revoked is None or not execution_revoked())

    bind_policy(
        state, ctx.execution_policy, runtime=ctx._execution_policy_runtime,
        live=turn_live,
    )

    def objective_provider():
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        if ctx.objective_storage_error:
            raise ObjectiveRuntimeError("storage_unavailable", ctx.objective_storage_error)
        return ctx.objective_storage

    state["_objective_storage_provider"] = objective_provider

    def remote_tool_dispatch_allowed() -> bool:
        """Refuse client dispatches once this state is no longer a live session."""
        return (
            turn_live()
            and not state.get("_objective_recovery_pending")
            and not ctx.objective_storage_error
            and _session_path(working_dir=ctx.working_dir, session_id=sid).exists()
        )

    def session_summary_allowed() -> bool:
        return (
            session_live()
            and _session_path(working_dir=ctx.working_dir, session_id=sid).exists()
        )

    def checkpoint() -> None:
        if not session_summary_allowed():
            return
        state["updated_at"] = _now_utc()
        if state.get("_turn_in_flight"):
            turn_identity = (state.get("_current_turn_id"), state.get("_turn_token"))
            turn_key = str(turn_identity[0])
            evidence = (state.get("_tool_evidence_by_turn") or {}).get(turn_key) or []
            rounds = (state.get("_turn_evidence_rounds_by_turn") or {}).get(turn_key) or []
            marker = (*turn_identity, len(evidence), len(rounds))
            previous = state.get("_turn_recovery_journaled")
            approval_uid = unstarted_approval_uid(state)
            if previous != marker or approval_uid is not None:
                kind = (
                    "turn_progress" if isinstance(previous, tuple)
                    and previous[:2] == turn_identity else "turn_started"
                )
                event = {"kind": kind, "turn_id": state.get("_current_turn_id")}
                sequence = checkpoint_journal_sequence(state)
                if approval_uid is not None:
                    event[APPROVAL_STARTED_UID] = approval_uid
                journal(event)
                if approval_uid is not None and checkpoint_journal_sequence(state) > sequence:
                    state.pop(UNSTARTED_APPROVAL, None)
                state["_turn_recovery_journaled"] = marker
            signal_session_update(ctx, sid)
            return
        state.pop("_turn_recovery_journaled", None)
        schedule_session_checkpoint(working_dir=ctx.working_dir, session_id=sid, state=state)
        signal_session_update(ctx, sid)

    def journal(event: dict[str, Any]) -> bool:
        return append_session_checkpoint_journal(
            working_dir=ctx.working_dir,
            session_id=sid,
            state=state,
            event=event,
        )

    bind_session_persistence(
        state, lambda: ctx.sessions.get(sid) is state,
        checkpoint_allowed=session_summary_allowed,
    )
    state["_session_checkpoint"] = checkpoint
    state["_session_summary_allowed"] = session_summary_allowed
    state["_session_journal"] = journal
    state["_remote_tool_dispatch_allowed"] = remote_tool_dispatch_allowed


def get_session_event(ctx: ServerContext, sid: str) -> asyncio.Event:
    if sid not in ctx.session_update_events:
        ctx.session_update_events[sid] = asyncio.Event()
    return ctx.session_update_events[sid]


def heal_session_state(ctx: ServerContext, sid: str, state: dict[str, Any]) -> bool:
    """Heal turns that were left in a non-terminal state by a server crash.

    Recovery and turn-ownership guards prevent us from interrupting live work:
    1. A suspended recovery is waiting for tool results or client credentials.
    2. `lock.locked()` — request handler holds the lock for its whole turn.
    3. `_running_turn_id` — set by `_apply_user_message` when a turn starts
       and cleared by `_append_assistant` when it finalizes. Survives across
       worker thread boundaries where the asyncio.Lock check alone is racy
       (e.g. session reloaded from disk in a fresh in-memory dict).

    The wording mentions only "server restart" — superseded turns get their
    own dedicated message in `_apply_user_message`, and timeout-exhausted
    turns surface their own ERROR. If the user sees this message it really
    means the worker died mid-turn.
    """
    recovery_resume_active = state.get("_recovery_resume_active")
    if recovery_resume_active:
        return False
    from tars.server.client_model_recovery import client_model_resume_suspended
    from tars.server.restart_resume_recovery import remote_tool_resume_suspended

    if remote_tool_resume_suspended(state) or client_model_resume_suspended(state):
        return False
    lock = ctx.locks.get(sid)
    if lock is not None and lock.locked():
        return False
    running_turn_id = state.get("_running_turn_id")
    if isinstance(running_turn_id, int):
        skip_turn_id: int | None = running_turn_id
    else:
        skip_turn_id = None
    healed = interrupt_open_turns(
        state,
        updated_at=_now_utc(),
        reason="Server restarted before this turn produced a response.",
        assistant_text=(
            "Server restarted before this turn produced a response. "
            "Resend the same message to retry."
        ),
        skip_turn_id=skip_turn_id,
    )
    if healed:
        _save_session(working_dir=ctx.working_dir, session_id=sid, state=state)
    return healed


def reuse_existing_state(
    ctx: ServerContext,
    *,
    sid: str,
    user_id: str = LOCAL_USER_ID,
    workspace_dir: str | None = None,
    enforce_ownership: bool = True,
) -> dict[str, Any] | None:
    """Hydrate and return an existing session only when it exists and matches ownership."""
    workspace_dir = resolved_workspace_path(workspace_dir) if workspace_dir else None
    wait_for_startup_session(ctx, sid)
    sid_is_well_formed = is_client_session_id(sid)
    existing = ctx.sessions.get(sid)
    if (
        existing is not None and not existing.get("_session_deleted")
        and sid in ctx.locks and "_objective_storage_provider" in existing
        and "_session_persistence_binding" in existing
        and (not enforce_ownership or session_matches_request(
            existing, user_id=user_id, workspace_dir=workspace_dir,
        ))
    ):
        save_lock = session_save_lock(sid)
        if save_lock.acquire(blocking=False):
            try:
                if ctx.sessions.get(sid) is existing and not existing.get("_session_deleted"):
                    heal_session_state(ctx, sid, existing)
                    return existing
            finally:
                save_lock.release()
        elif ctx.sessions.get(sid) is existing and not existing.get("_session_deleted"):
            return existing
    with session_save_lock(sid):
        state = ctx.sessions.get(sid)
        if state is None and sid_is_well_formed:
            path = _session_path(working_dir=ctx.working_dir, session_id=sid)
            if path.exists():
                state = _load_session(working_dir=ctx.working_dir, session_id=sid)
                restore_unstarted_approval(state)
        if state is not None and (
            not enforce_ownership or session_matches_request(
                state, user_id=user_id, workspace_dir=workspace_dir
            )
        ):
            ctx.locks.setdefault(sid, asyncio.Lock())
            hydrated = ctx.sessions.get(sid) is not state
            ctx.sessions[sid] = state
            if hydrated or "_objective_storage_provider" not in state:
                attach_session_checkpoint(ctx, sid, state)
            heal_session_state(ctx, sid, state)
            return state
    return None


def get_or_create_state(
    ctx: ServerContext,
    *,
    sid: str | None,
    user_id: str = LOCAL_USER_ID,
    workspace_dir: str | None = None,
    enforce_ownership: bool = True,
) -> tuple[str, dict[str, Any], bool]:
    """Resolve a session id to in-memory state, creating it if needed.

    When `enforce_ownership=True` (default), an existing session is only
    reused if it belongs to `user_id` *and* (when `workspace_dir` is given)
    its `working_dir` matches. Mismatches fall through to creating a fresh
    session tagged for the requesting user/workspace — this is the
    session-scope guarantee that the new-window/wrong-project bug
    needed.
    """
    workspace_dir = resolved_workspace_path(workspace_dir) if workspace_dir else None
    if sid:
        wait_for_startup_session(ctx, sid)
    sid_is_well_formed = is_client_session_id(sid)
    if sid:
        existing = ctx.sessions.get(sid)
        if (
            existing is not None and not existing.get("_session_deleted")
            and sid in ctx.locks and "_objective_storage_provider" in existing
            and "_session_persistence_binding" in existing
            and (not enforce_ownership or session_matches_request(
                existing, user_id=user_id, workspace_dir=workspace_dir,
            ))
        ):
            # Async routes also call this synchronously. A live lookup must not
            # wait behind durable objective I/O, install a map entry or rebind
            # authority. Opportunistic healing still uses the lifecycle mutex.
            save_lock = session_save_lock(sid)
            if save_lock.acquire(blocking=False):
                try:
                    if ctx.sessions.get(sid) is existing and not existing.get("_session_deleted"):
                        heal_session_state(ctx, sid, existing)
                        return sid, existing, False
                finally:
                    save_lock.release()
            elif ctx.sessions.get(sid) is existing and not existing.get("_session_deleted"):
                return sid, existing, False
        # The same mutex orders hydration, import, delete and durable commits.
        # Startup waits happen above it; model inference never happens here.
        with session_save_lock(sid):
            state = ctx.sessions.get(sid)
            if state is None and sid_is_well_formed:
                path = _session_path(working_dir=ctx.working_dir, session_id=sid)
                if path.exists():
                    state = _load_session(working_dir=ctx.working_dir, session_id=sid)
                    # The restored view is written only by a later owner-bound save.
                    restore_unstarted_approval(state)
            if state is not None:
                if not enforce_ownership or session_matches_request(
                    state, user_id=user_id, workspace_dir=workspace_dir
                ):
                    ctx.locks.setdefault(sid, asyncio.Lock())
                    hydrated = ctx.sessions.get(sid) is not state
                    ctx.sessions[sid] = state
                    if hydrated or "_objective_storage_provider" not in state:
                        attach_session_checkpoint(ctx, sid, state)
                    heal_session_state(ctx, sid, state)
                    return sid, state, False
            elif sid_is_well_formed:
                from tars.server.session_deletion import has_pending_session_deletion

                if has_pending_session_deletion(ctx, sid):
                    raise RuntimeError("Session deletion is pending; retry deletion first")
                return _create_state(ctx, sid, user_id, workspace_dir)

    # Honor unseen well-formed client ids atomically above; otherwise mint one.
    new_id = secrets.token_urlsafe(18)
    with session_save_lock(new_id):
        return _create_state(ctx, new_id, user_id, workspace_dir)


def _create_state(ctx, new_id, user_id, workspace_dir):
    state = _new_state(
        working_dir=workspace_dir or ctx.working_dir,
        user_id=user_id,
    )
    state["session_id"] = new_id
    apply_repository_context(state, workspace_dir or ctx.working_dir)
    state["created_at"] = _now_utc()
    state["updated_at"] = state["created_at"]
    published = False
    bind_session_persistence(
        state, lambda: ctx.sessions.get(new_id) is state or (
            not published and new_id not in ctx.sessions
        ),
    )
    _save_session(working_dir=ctx.working_dir, session_id=new_id, state=state)
    # Publish only after the initial save. The lifecycle lock also prevents a
    # deferred first snapshot from racing the live authority binding.
    ctx.sessions[new_id] = state
    published = True
    ctx.locks[new_id] = asyncio.Lock()
    attach_session_checkpoint(ctx, new_id, state)
    mark_startup_session_ready(ctx, new_id)
    return new_id, state, True
