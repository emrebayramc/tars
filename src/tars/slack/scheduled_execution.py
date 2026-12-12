"""Reconcile scheduled jobs against durable Slack turn records, without replaying work."""
from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial

from tars.slack.scheduled_turns import RECOVERABLE_JOB_STATUSES, ScheduledTurn, ScheduledTurnStore
from tars.slack.session_store import SlackSessionStore
from tars.slack.tool_approval import pending_approval_uid
from tars.slack.turn_execution import (
    SCHEDULED_JOB_FIELD,
    SlackTurnRequest,
    SlackTurnResult,
    agent_turn_result,
    current_turn,
)

_FINAL_TURN_STATES = {"completed", "failed", "interrupted", "awaiting_question"}
_log = logging.getLogger(__name__)


def scheduled_approval_job(jobs: ScheduledTurnStore, state: dict) -> ScheduledTurn | None:
    uid = pending_approval_uid(state)
    if uid is None:
        return None
    session_id = state["session_id"]
    job_id = (current_turn(state).get("extras") or {}).get(SCHEDULED_JOB_FIELD)
    if isinstance(job_id, str):
        job = jobs.get(job_id)
        if job and job.session_id == session_id and job.status in RECOVERABLE_JOB_STATUSES:
            return job
    return jobs.waiting_for_approval(session_id, uid)


def record_scheduled_result(jobs: ScheduledTurnStore, job: ScheduledTurn, result: SlackTurnResult) -> None:
    try:
        if result.approval_turn_uid:
            jobs.await_approval(job.id, result.approval_turn_uid)
            return
        status = {"completed": "succeeded", "needs_input": "interrupted"}.get(result.outcome, result.outcome)
        jobs.mark_finished(
            job_id=job.id, status=status, error="" if status in {"succeeded", "cancelled"} else result.text,
        )
    except OSError:
        _log.exception("Could not save status for scheduled Slack job %s; reconciliation deferred", job.id)


def _saved_result(state: dict, job: ScheduledTurn, *, allow_approval: bool) -> SlackTurnResult | None:
    turn = next((
        entry for entry in reversed(state.get("turns") or [])
        if (entry.get("extras") or {}).get(SCHEDULED_JOB_FIELD) == job.id
        or (job.approval_turn_uid and entry.get("turn_uid") == job.approval_turn_uid)
    ), {})
    uid = pending_approval_uid(state) if allow_approval else None
    if uid and turn.get("turn_uid") == uid:
        return SlackTurnResult(job.session_id, "", outcome="needs_input", approval_turn_uid=uid)
    if turn.get("status") in _FINAL_TURN_STATES and turn.get("assistant_text"):
        return agent_turn_result(state, turn)
    return None


def _reconcile_job(
    jobs: ScheduledTurnStore, job: ScheduledTurn, load_state: Callable[[], dict], *, allow_approval: bool,
) -> None:
    try:
        result = _saved_result(load_state(), job, allow_approval=allow_approval)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as error:
        error_type = type(error.__cause__ or error).__name__
        detail = f"Could not recover the saved Slack session ({error_type}); no work was replayed."
        _log.error("Scheduled job %s recovery failed: %s", job.id, detail)
        try:
            jobs.mark_recovery_pending(job.id, detail)
        except OSError:
            _log.exception("Could not persist deferred recovery for scheduled Slack job %s", job.id)
        return
    if result is None:
        detail = (
            "No saved final turn or pending approval was available." if allow_approval
            else "The Slack thread no longer uses the scheduled job's session."
        )
        result = SlackTurnResult(
            job.session_id, detail, outcome="interrupted",
        )
    record_scheduled_result(jobs, job, result)


def reconcile_thread_jobs(
    jobs: ScheduledTurnStore, sessions: SlackSessionStore, request: SlackTurnRequest,
    state: dict | None,
) -> None:
    """Retry deferred reconciliation on ordinary thread access, not job execution."""
    for job in jobs.recovery_pending_jobs(
        team_id=request.team_id, channel_id=request.channel_id, thread_ts=request.thread_ts,
    ):
        if state is not None and state["session_id"] == job.session_id:
            _reconcile_job(jobs, job, lambda: state, allow_approval=True)
        else:
            _reconcile_job(
                jobs, job, partial(sessions.load_saved_session, session_id=job.session_id),
                allow_approval=False,
            )


def recover_scheduled_turns(jobs: ScheduledTurnStore, sessions: SlackSessionStore) -> int:
    recoverable = jobs.recoverable_jobs()
    for job in recoverable:
        key = sessions.thread_key(team_id=job.team_id, channel_id=job.channel_id, thread_ts=job.thread_ts)
        _reconcile_job(
            jobs, job, partial(sessions.load_saved_session, session_id=job.session_id),
            allow_approval=sessions.thread_session_id(key) == job.session_id,
        )
    return len(recoverable)
