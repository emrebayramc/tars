"""Admitted Slack turn execution and source-bound result projection."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from tars.runtime_context import turn_resources
from tars.server.chat_state import _apply_user_message, approve_pending_plan
from tars.server.confirmation import ApprovalDecision, current_plan_approval
from tars.server.server_support import _run_turn
from tars.slack.renderer import summarize_progress
from tars.slack.scheduled_turns import ScheduledTurn
from tars.slack.session_store import SlackSessionStore

SCHEDULED_JOB_FIELD = "slack_scheduled_job_id"
SlackOutcome = Literal[
    "completed", "blocked", "cancelled", "failed", "interrupted", "needs_input", "unconfirmed",
]


@dataclass(frozen=True)
class SlackTurnRequest:
    team_id: str
    channel_id: str
    thread_ts: str
    user_id: str
    text: str
    on_progress: Callable[[list[str]], None] | None = None
    scheduled_job: ScheduledTurn | None = None
    approval: ApprovalDecision | None = None


@dataclass(frozen=True)
class SlackTurnResult:
    session_id: str
    text: str
    progress: str = ""
    private_approval: str | None = None
    outcome: SlackOutcome = "unconfirmed"
    approval_turn_uid: str | None = None
    plan_approval_turn_uid: str | None = None

    @property
    def awaiting_tool_approval(self) -> bool:
        return self.approval_turn_uid is not None


def run_admitted_turn(
    state: dict, request: SlackTurnRequest, store: SlackSessionStore, text: str, slot: str,
    *, scheduled_job: ScheduledTurn | None = None, approve_plan: bool = False,
) -> None:
    """Execute with a slot reserved before any user-turn state is changed."""
    state["_channel"] = "slack"
    _apply_user_message(state, text, [])
    if scheduled_job is not None:
        state["turns"][-1].setdefault("extras", {})[SCHEDULED_JOB_FIELD] = scheduled_job.id
    state["_turn_token"] = state.get("_turn_token") or "slack"
    if approve_plan and not approve_pending_plan(state):
        raise RuntimeError("Plan approval changed before execution.")
    state["_file_changes"] = []
    state["_reasoning_stream_chunks"] = []
    progress = state["_progress_lines"] = [f"{state.get('_mode', 'execute').title()} mode: Slack request."]
    if request.on_progress is not None:
        request.on_progress(list(progress))

    def append_progress(message: str) -> None:
        if not progress or progress[-1] != message:
            progress.append(message)
            if request.on_progress is not None:
                request.on_progress(list(progress))

    resources = turn_resources(state)
    try:
        resources.on_progress = append_progress
        store.save_state(session_id=state["session_id"], state=state)
        _run_turn(state, state["user_text"], slot)
        store.save_state(session_id=state["session_id"], state=state)
    finally:
        resources.on_progress = None


def current_turn(state: dict) -> dict:
    uid = state.get("_current_turn_uid")
    return next((entry for entry in reversed(state.get("turns") or [])
                 if entry.get("turn_uid") == uid), {}) if uid else {}


def agent_turn_result(state: dict, turn: dict | None = None) -> SlackTurnResult:
    turn = current_turn(state) if turn is None else turn
    journal_status = turn.get("status")
    receipt = (turn.get("extras") or {}).get("outcome") or {}
    recorded = receipt.get("status") if receipt.get("turn_uid") == turn.get("turn_uid") else None
    outcome: SlackOutcome
    if journal_status == "interrupted":
        outcome = "interrupted"
    elif journal_status in {"awaiting_approval", "awaiting_question"}:
        outcome = "needs_input"
    elif recorded in {"completed", "blocked", "cancelled", "needs_input"}:
        outcome = recorded
    elif journal_status == "failed":
        outcome = "failed"
    else:
        outcome = "unconfirmed"
    uid = turn.get("turn_uid")
    return SlackTurnResult(
        state["session_id"], str(turn.get("assistant_text") or "(no output)"),
        progress=summarize_progress(state.get("_progress_lines") or []), outcome=outcome,
        plan_approval_turn_uid=uid if current_plan_approval(state, uid) else None,
    )
