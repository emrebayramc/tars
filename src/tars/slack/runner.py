from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tars.chat_modes import (
    AUTO_CHAT_MODE,
    normalize_chat_mode,
    resolve_chat_mode,
)
from tars.server.agent_turns import (
    active_agent_turn_end,
    format_server_busy_message,
    snapshot_active_agent_turns,
    try_active_agent_turn_begin,
)
from tars.server.chat_state import (
    clear_pending_plan,
    pending_plan_approval_error,
)
from tars.server.confirmation import (
    PLAN_APPROVAL_BLOCKED_PREFIX,
    approval_command_message,
    current_tool_approval,
    resolve_approval,
)
from tars.server.repository_context import apply_repository_context
from tars.server.workspace_registry import ManagedWorkspaceStore, WorkspaceError
from tars.slack.config import SlackClientConfig
from tars.slack.git_context import repo_status
from tars.slack.scheduled_execution import (
    reconcile_thread_jobs,
    record_scheduled_result,
    recover_scheduled_turns,
    scheduled_approval_job,
)
from tars.slack.scheduled_turns import (
    ScheduledTurn,
    ScheduledTurnStore,
    parse_schedule_command,
    utc_iso,
)
from tars.slack.session_store import SlackSessionLoadError, SlackSessionStore
from tars.slack.tool_approval import (
    CANCEL_TOOL_REQUEST,
    REVIEW_TOOL_REQUEST,
    TOOL_APPROVAL_UNAVAILABLE,
    is_approval_owner,
    pending_approval_uid,
    private_tool_approval,
)
from tars.slack.turn_execution import (
    SlackTurnRequest,
    SlackTurnResult,
    agent_turn_result,
    run_admitted_turn,
)
from tars.turn import concise_exception
from tars.utils import normalize

_log = logging.getLogger(__name__)

_MODE_RE = re.compile(r"^mode\s+(auto|execute|plan|investigate|video)\s*$", re.IGNORECASE)


class SlackTurnRunner:
    def __init__(
        self,
        *,
        config: SlackClientConfig,
        store: SlackSessionStore,
        scheduled_turn_store: ScheduledTurnStore | None = None,
        now_utc: Callable[[], datetime] | None = None,
    ):
        self._config = config
        self._store = store
        self._scheduled_turn_store = scheduled_turn_store or ScheduledTurnStore(
            path=config.scheduled_turn_store_path
        )
        self._workspaces = ManagedWorkspaceStore(
            working_dir=str(config.workspace_registry_dir),
            workspace_root=str(config.workspace_root),
        )
        self._now_utc = now_utc or (lambda: datetime.now(UTC))

    def run(self, request: SlackTurnRequest) -> SlackTurnResult:
        key = SlackSessionStore.thread_key(
            team_id=request.team_id,
            channel_id=request.channel_id,
            thread_ts=request.thread_ts,
        )
        text = request.text.strip()
        try:
            state = self._store.load_thread_session(key=key)
        except SlackSessionLoadError as error:
            if command := self._handle_scheduled_command(request, text):
                _log.warning("Serving scheduled job command without session recovery: %s", error)
                return SlackTurnResult(session_id="", text=f"{command}\n\n{error} Job recovery is deferred.")
            raise
        session_id = state["session_id"] if state is not None else ""
        job = request.scheduled_job
        if job is not None and (state is None or job.session_id != session_id):
            return SlackTurnResult(
                job.session_id, "The scheduled job did not start: its thread session changed.",
                outcome="interrupted",
            )
        reconcile_thread_jobs(self._scheduled_turn_store, self._store, request, state)
        if command := self._handle_scheduled_command(request, text):
            return SlackTurnResult(session_id=session_id, text=command)

        self._migrate_legacy_workspace_owner(request.team_id)
        workspace_owner = self._workspace_owner(request.team_id)
        try:
            workspace = self._workspace_for_thread(
                key=key,
                workspace_owner=workspace_owner,
            )
            workspace_dir = self._workspaces.path_for_user(
                workspace_id=workspace.id,
                user_id=workspace_owner,
            )
        except WorkspaceError as error:
            return SlackTurnResult(session_id="", text=f"Workspace error: {error}", outcome="failed")
        if state is None:
            session_id, state, _created = self._store.get_or_create(key=key, user_id=request.user_id)
        if job is not None and current_tool_approval(
            state, pending_approval_uid(state), workspace_dir=workspace_dir,
        ) is not None:
            return SlackTurnResult(
                session_id, "The scheduled job did not start: its thread has a pending tool request.",
                outcome="interrupted",
            )
        apply_repository_context(state, workspace_dir)
        if not text and request.approval is None:
            return SlackTurnResult(
                session_id=session_id,
                text="Send a request after mentioning TARS.",
            )

        command = self._handle_command(
            key=key,
            state=state,
            session_id=session_id,
            workspace_owner=workspace_owner,
            text=text,
        )
        if command:
            return SlackTurnResult(session_id=session_id, text=command)

        schedule = self._handle_schedule_request(
            session_id=session_id,
            team_id=request.team_id,
            channel_id=request.channel_id,
            thread_ts=request.thread_ts,
            user_id=request.user_id,
            text=text,
        )
        if schedule:
            return SlackTurnResult(session_id=session_id, text=schedule)

        approval_kind = None
        if request.approval is not None:
            if not is_approval_owner(state, request.user_id):
                return SlackTurnResult(
                    session_id, f"Only the Slack session owner can decide {request.approval.kind} approval.",
                )
            try:
                approval_kind = resolve_approval(state, request.approval, text, workspace_dir=workspace_dir)
            except ValueError as error:
                return SlackTurnResult(session_id, str(error))
            if approval_kind == "tool" and private_tool_approval(
                state, user_id=request.user_id, workspace_dir=workspace_dir,
            ) is None:
                return self._tool_approval_reply(state, request, workspace_dir)
            plan_error = pending_plan_approval_error(state) if approval_kind == "plan" else ""
            if plan_error:
                clear_pending_plan(state)
                self._store.save_state(session_id=session_id, state=state)
                return SlackTurnResult(session_id, f"{PLAN_APPROVAL_BLOCKED_PREFIX} {plan_error}", outcome="blocked")
        elif text.lower() == CANCEL_TOOL_REQUEST:
            if not isinstance(state.get("pending_tool"), dict):
                return SlackTurnResult(session_id, "There is no pending tool request to cancel.")
            if not is_approval_owner(state, request.user_id):
                return SlackTurnResult(session_id, "Only the Slack session owner can decide tool approval.")
            approval_kind = "tool_cancel"
        elif text.lower() == REVIEW_TOOL_REQUEST:
            if not isinstance(state.get("pending_tool"), dict):
                return SlackTurnResult(session_id, "There is no pending tool request to review.")
            return self._tool_approval_reply(state, request, workspace_dir)
        tool_decision = approval_kind in {"tool", "tool_cancel"}

        source_uid = state.get("_current_turn_uid")
        paused_job = scheduled_approval_job(self._scheduled_turn_store, state)
        slot = try_active_agent_turn_begin()
        if slot is None:
            return SlackTurnResult(
                session_id, format_server_busy_message(snapshot_active_agent_turns()), outcome="interrupted",
            )
        try:
            repo_status(Path(str(state.get("working_dir") or self._config.repo_root)))
            if approval_kind in {"plan", "tool"}:
                state["_mode"] = "execute"
            turn_text = (
                approval_command_message(approval_kind) if approval_kind
                else self._prepare_turn_text(key=key, state=state, text=text)
            )
            run_admitted_turn(
                state, request, self._store, turn_text, slot,
                scheduled_job=job or (paused_job if tool_decision else None),
                approve_plan=approval_kind == "plan",
            )
            if pending_approval_uid(state):
                result = self._tool_approval_reply(state, request, workspace_dir)
            else:
                result = agent_turn_result(state)
        except Exception as exc:
            _log.exception("Slack turn failed")
            state["last_exception"] = concise_exception(traceback.format_exc())
            self._store.save_state(session_id=session_id, state=state)
            result = SlackTurnResult(session_id, f"ERROR: {type(exc).__name__}: {exc}", outcome="failed")
        finally:
            active_agent_turn_end(slot)
        if paused_job is not None and state.get("_current_turn_uid") != source_uid:
            if tool_decision:
                record_scheduled_result(self._scheduled_turn_store, paused_job, result)
            else:
                self._interrupt_scheduled_approval(paused_job)
        return result

    @staticmethod
    def _tool_approval_reply(state, request: SlackTurnRequest, workspace_dir: str) -> SlackTurnResult:
        session_id = state["session_id"]
        uid = pending_approval_uid(state)
        if uid is None:
            return SlackTurnResult(session_id, TOOL_APPROVAL_UNAVAILABLE, outcome="blocked")
        if not is_approval_owner(state, request.user_id):
            return SlackTurnResult(
                session_id,
                f"The Slack session owner can reply `{REVIEW_TOOL_REQUEST}` to see the private preview.",
                outcome="needs_input", approval_turn_uid=uid,
            )
        preview = private_tool_approval(state, user_id=request.user_id, workspace_dir=workspace_dir)
        if preview is None:
            return SlackTurnResult(
                session_id, TOOL_APPROVAL_UNAVAILABLE, outcome="needs_input", approval_turn_uid=uid,
            )
        return SlackTurnResult(
            session_id,
            f"Tool approval is pending. Review the private preview or reply `{REVIEW_TOOL_REQUEST}` to resend it.",
            private_approval=preview,
            outcome="needs_input", approval_turn_uid=uid,
        )

    def claim_due_scheduled_turns(self, *, limit: int = 3) -> list[ScheduledTurn]:
        return self._scheduled_turn_store.claim_due(now_utc=self._now_utc(), limit=limit)

    def mark_scheduled_turn_failed(self, job: ScheduledTurn, *, error: str) -> None:
        record_scheduled_result(
            self._scheduled_turn_store, job, SlackTurnResult(job.session_id, error, outcome="failed"),
        )

    def run_scheduled(self, job: ScheduledTurn) -> SlackTurnResult:
        result = self.run(SlackTurnRequest(
            team_id=job.team_id, channel_id=job.channel_id, thread_ts=job.thread_ts,
            user_id=job.user_id, text=self.scheduled_turn_prompt(job), scheduled_job=job,
        ))
        record_scheduled_result(self._scheduled_turn_store, job, result)
        return result

    def _interrupt_scheduled_approval(self, job: ScheduledTurn | None) -> None:
        if job is not None:
            self._scheduled_turn_store.mark_finished(
                job_id=job.id, status="interrupted", error="A new Slack request superseded the tool approval.",
            )

    def recover_scheduled_turns(self) -> int:
        return recover_scheduled_turns(self._scheduled_turn_store, self._store)

    def scheduled_turn_prompt(self, job: ScheduledTurn) -> str:
        return (
            f"Run scheduled turn `{job.id}`.\n"
            f"Requested by Slack user `{job.user_id}` at {utc_iso(job.created_at_utc)}.\n"
            "Run this now and report the result in this Slack thread.\n\n"
            "Task:\n"
            f"{job.resolved_task_text}"
        )

    def _workspace_owner(self, team_id: str) -> str:
        return self._config.workspace_owner_id or f"slack:{team_id or 'unknown-team'}"

    def _migrate_legacy_workspace_owner(self, team_id: str) -> None:
        shared_owner = self._config.workspace_owner_id
        if shared_owner:
            self._workspaces.migrate_owner(
                source_user_id=f"slack:{team_id or 'unknown-team'}",
                target_user_id=shared_owner,
            )

    def _workspace_for_thread(self, *, key: str, workspace_owner: str):
        selected_workspace_id = self._store.get_workspace_id(key=key)
        if selected_workspace_id:
            try:
                return self._workspaces.get_for_user(
                    workspace_id=selected_workspace_id,
                    user_id=workspace_owner,
                )
            except WorkspaceError:
                pass
        workspace = self._workspaces.ensure_existing(
            user_id=workspace_owner,
            path=str(self._config.repo_root),
            name="Default repository",
            repo_url=self._config.repo_url,
        )
        self._store.set_workspace_id(
            key=key,
            workspace_id=workspace.id,
            reset_session=False,
        )
        return workspace

    def _render_workspaces(self, workspace_owner: str) -> str:
        workspaces = self._workspaces.list_for_user(workspace_owner)
        if not workspaces:
            return "No managed workspaces are available. Use `clone <repository-url>`."
        lines = ["Managed workspaces:"]
        for workspace in workspaces:
            status = workspace.status
            if workspace.error:
                status = f"{status}: {workspace.error}"
            lines.append(f"- `{workspace.id}` — {workspace.name} — {status}")
        lines.append("Use `workspace <id>` to select a ready repository for this thread.")
        return "\n".join(lines)

    def _prepare_turn_text(self, *, key: str, state: dict[str, Any], text: str) -> str:
        clear_pending_plan(state)
        stored_mode = normalize_chat_mode(self._store.get_mode(key=key), default=AUTO_CHAT_MODE)
        state["_mode_picker"] = stored_mode
        state["_mode"] = resolve_chat_mode(text, state, requested_mode=stored_mode)
        return text

    def _handle_command(
        self,
        *,
        key: str,
        state: dict[str, Any],
        session_id: str,
        workspace_owner: str,
        text: str,
    ) -> str:
        norm = normalize(text)
        stripped = text.strip()
        lowered = stripped.lower()
        if norm == "workspaces":
            return self._render_workspaces(workspace_owner)
        if lowered.startswith("workspace "):
            requested_workspace_id = stripped.split(None, 1)[1].strip()
            if not requested_workspace_id:
                return "Usage: `workspace <workspace-id>` or `workspaces`."
            try:
                workspace = self._workspaces.get_for_user(
                    workspace_id=requested_workspace_id,
                    user_id=workspace_owner,
                )
                self._workspaces.path_for_user(
                    workspace_id=workspace.id,
                    user_id=workspace_owner,
                )
            except WorkspaceError as error:
                return f"Workspace selection failed: {error}"
            self._store.set_workspace_id(key=key, workspace_id=workspace.id)
            self._interrupt_scheduled_approval(scheduled_approval_job(self._scheduled_turn_store, state))
            return (
                f"Workspace `{workspace.name}` selected. The next message starts a fresh "
                "TARS session in that repository."
            )
        if lowered.startswith("clone "):
            repository_url = stripped.split(None, 1)[1].strip()
            if not repository_url:
                return "Usage: `clone <https-or-ssh-repository-url>`."
            try:
                workspace = self._workspaces.start_clone(
                    user_id=workspace_owner,
                    repo_url=repository_url,
                )
            except WorkspaceError as error:
                return f"Clone request failed: {error}"
            return (
                f"Clone started for `{workspace.name}` as workspace `{workspace.id}`. "
                "Run `workspaces` for its status, then `workspace <id>` to select it."
            )
        if norm in {"status", "repo"}:
            status = repo_status(Path(str(state.get("working_dir") or self._config.repo_root)))
            return (
                f"Repo: `{status.root}`\n"
                f"Branch: `{status.branch}`\n"
                f"HEAD: `{status.head}`\n"
                f"Remote: `{status.remote or '(none)'}`\n"
                f"Session: `{session_id}`"
            )
        if norm in {"reset", "new session"}:
            self._store.reset(key=key)
            self._interrupt_scheduled_approval(scheduled_approval_job(self._scheduled_turn_store, state))
            return (
                "Slack thread mapping reset. The next message in this thread will create "
                "a fresh TARS session."
            )

        match = _MODE_RE.match(text.strip())
        if match:
            requested = normalize_chat_mode(match.group(1), default="execute")
            self._store.set_mode(key=key, mode=requested)
            return f"Mode set to `{requested}` for this Slack thread."
        return ""

    def _handle_scheduled_command(self, request: SlackTurnRequest, text: str) -> str:
        lowered = text.lower()
        scope = {
            "team_id": request.team_id, "channel_id": request.channel_id,
            "thread_ts": request.thread_ts, "user_id": request.user_id,
        }
        if lowered == "scheduled":
            return self._render_scheduled_list(**scope)
        if lowered.startswith("scheduled "):
            return self._render_scheduled_detail(text.split(None, 1)[1].strip(), **scope)
        if lowered.startswith("cancel scheduled "):
            return self._cancel_scheduled(job_id=text[len("cancel scheduled "):].strip(), **scope)
        return ""

    def _handle_schedule_request(
        self,
        *,
        session_id: str,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
        text: str,
    ) -> str:
        try:
            parsed = parse_schedule_command(text, now_utc=self._now_utc())
        except ValueError as error:
            return str(error)
        if parsed is None:
            return ""

        job = self._scheduled_turn_store.create(
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
            user_id=user_id,
            session_id=session_id,
            original_request=text,
            resolved_task_text=parsed.task_text,
            run_at_utc=parsed.run_at_utc,
            timezone_name=parsed.timezone_name,
        )
        local_run = job.run_at_utc.astimezone(ZoneInfo(job.timezone_name))
        return (
            f"Scheduled `{job.id}` for {local_run:%Y-%m-%d %H:%M} {job.timezone_name} "
            f"({utc_iso(job.run_at_utc)}).\n"
            f"I will run:\n{job.resolved_task_text}"
        )

    def _render_scheduled_list(
        self,
        *,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
    ) -> str:
        jobs = self._scheduled_turn_store.list_jobs(
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
            user_id=user_id,
            limit=20,
        )
        if not jobs:
            return "No scheduled jobs for this thread."
        lines = ["Scheduled jobs:"]
        for job in jobs:
            run_label = utc_iso(job.run_at_utc)
            lines.append(f"- `{job.id}` — {job.status} — run_at {run_label}")
        return "\n".join(lines)

    def _render_scheduled_detail(
        self,
        job_id: str,
        *,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
    ) -> str:
        job = self._scheduled_turn_store.get(job_id)
        if job is None:
            return f"Scheduled job `{job_id}` was not found."
        if (
            job.team_id != team_id
            or job.channel_id != channel_id
            or job.thread_ts != thread_ts
            or job.user_id != user_id
        ):
            return f"Scheduled job `{job_id}` was not found."
        lines = [
            f"Job: `{job.id}`",
            f"Status: `{job.status}`",
            f"Run at: `{utc_iso(job.run_at_utc)}` ({job.timezone_name})",
            f"Created: `{utc_iso(job.created_at_utc)}`",
            f"Task: {job.resolved_task_text}",
        ]
        if job.started_at_utc is not None:
            lines.append(f"Started: `{utc_iso(job.started_at_utc)}`")
        if job.finished_at_utc is not None:
            lines.append(f"Finished: `{utc_iso(job.finished_at_utc)}`")
        if job.last_error:
            lines.append(f"Last error: {job.last_error}")
        return "\n".join(lines)

    def _cancel_scheduled(
        self,
        *,
        job_id: str,
        team_id: str,
        channel_id: str,
        thread_ts: str,
        user_id: str,
    ) -> str:
        if not job_id:
            return "Usage: `cancel scheduled <job_id>`."
        job = self._scheduled_turn_store.cancel(
            job_id=job_id,
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
            user_id=user_id,
        )
        if job is None:
            return f"Scheduled job `{job_id}` was not found."
        if job.status == "cancelled":
            return f"Cancelled scheduled job `{job.id}`."
        return f"Scheduled job `{job.id}` is already `{job.status}` and cannot be cancelled."
