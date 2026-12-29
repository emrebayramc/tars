from __future__ import annotations

import asyncio
import logging
from functools import partial

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from tars.runtime_context import turn_resources
from tars.server.agent_turns import (
    format_server_busy_message,
    max_concurrent_agent_turns,
    snapshot_active_agent_turns,
)
from tars.server.async_session_io import persist_session
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import (
    _append_assistant,
    _apply_user_message,
    _save_uploads,
    _session_id,
    approve_pending_plan,
    pending_plan_approval_error,
)
from tars.server.chat_turn_input import MessageText, prepare_chat_turn
from tars.server.client_model_recovery import bind_client_model_connection
from tars.server.confirmation import approval_command_message, parse_approval_decision, resolve_approval
from tars.server.objective_recovery_route import persist_chat_admission, recovery_preflight_error
from tars.server.repository_context import (
    apply_repository_context,
    pin_turn_repository,
)
from tars.server.request_workspace import WorkspaceRequestError, validate_request_workspace
from tars.server.server_context import (
    ServerContext,
    attach_session_checkpoint,
    get_or_create_state,
    request_user_id,
    signal_session_update,
)
from tars.server.server_support import (
    _apply_local_project_skills,
    _apply_workspace_context,
)
from tars.server.session_event_log import get_or_create_event_log
from tars.server.session_store import save_session as _save_session
from tars.server.staged_approval_turn import StagedApprovalTurn
from tars.server.stream_state import _configure_remote_tool_execution, remote_tool_execution_error
from tars.server.turn_admission import admit_turn, draining_turn_response
from tars.server.workspace_registry import WorkspaceError

_log = logging.getLogger("tars.server")


def _clone_workspace_command(ctx: ServerContext, *, user_id: str, message: str) -> str | None:
    command, _separator, repository_url = message.strip().partition(" ")
    if command.lower() != "clone":
        return None
    repository_url = repository_url.strip()
    if not repository_url:
        return "Usage: `clone <https-or-ssh-repository-url>`."
    try:
        workspace = ctx.workspace_store.start_clone(user_id=user_id, repo_url=repository_url)
    except WorkspaceError as error:
        _log.warning("clone workspace request failed: %s", error)
        return "Clone request failed."
    return (
        f"Clone started for `{workspace.name}` as workspace `{workspace.id}`. "
        "Refresh workspaces when its status is ready, then select it to start a session."
    )


def _resolve_user(ctx: ServerContext, request: Request) -> str:
    return request_user_id(
        request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
    )


def register_chat_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/chat")
    async def api_chat(
        request: Request,
        message: MessageText = "",
        workspace_dir: str = Form(""),
        workspace_id: str = Form(""),
        workspace_context: str = Form(""),
        local_project_skills: str = Form(""),
        session_id: str = Form(""),
        approval: str = Form(""),
        files: list[UploadFile] = File(default_factory=list),
    ) -> JSONResponse:
        from tars.server.client_provider_credentials import qwen_connection

        try:
            connection = qwen_connection(request)
            approval_decision = parse_approval_decision(approval)
        except ValueError as exc:
            _log.warning("invalid chat request parameters: %s", exc)
            return JSONResponse({"ok": False, "error": "Invalid request parameters"}, status_code=400)
        try:
            ws_for_resolution = validate_request_workspace(workspace_dir)
        except WorkspaceRequestError as exc:
            return JSONResponse({"ok": False, "error": exc.detail}, status_code=400)
        target_sid = session_id.strip() or _session_id(request)
        user_id = _resolve_user(ctx, request)
        if workspace_id.strip():
            try:
                managed_workspace = ctx.workspace_store.path_for_user(
                    workspace_id=workspace_id.strip(), user_id=user_id
                )
            except WorkspaceError as error:
                _log.warning("managed workspace lookup failed: %s", error)
                return JSONResponse({"ok": False, "error": "Workspace not found"}, status_code=404)
            if (
                ws_for_resolution
                and ws_for_resolution != managed_workspace
            ):
                return JSONResponse(
                    {"ok": False, "error": "workspace_id and workspace_dir disagree"},
                    status_code=400,
                )
            try:
                ws_for_resolution = validate_request_workspace(managed_workspace)
            except WorkspaceRequestError as exc:
                return JSONResponse({"ok": False, "error": exc.detail}, status_code=400)
        sid, state, is_new = await asyncio.to_thread(
            get_or_create_state, ctx, sid=target_sid, user_id=user_id,
            workspace_dir=ws_for_resolution,
        )
        lock = ctx.locks[sid]
        draining = draining_turn_response(state, lock)
        if draining is not None:
            return draining

        async with admit_turn(lock, state=state, session_id=sid, turn_id=state.get("_current_turn_id")) as admission:
            clone_response = _clone_workspace_command(ctx, user_id=user_id, message=message)
            if clone_response is not None:
                _apply_user_message(state, message, [])
                state["assistant_text"] = clone_response
                _append_assistant(state)
                await persist_session(_save_session, ctx.working_dir, sid, state)
                signal_session_update(ctx, sid)
                response = JSONResponse({
                    "ok": True, "session_id": sid,
                    "turn_id": state.get("_current_turn_id"),
                    "turn_uid": state.get("_current_turn_uid"),
                    "event_offset": 0, "immediate_response": clone_response,
                })
                if is_new:
                    response.set_cookie("tars_session", sid, httponly=True, samesite="lax")
                return response
            recovery_error = recovery_preflight_error(state)
            if recovery_error is not None:
                return recovery_error
            try:
                approval_kind = resolve_approval(
                    state, approval_decision, message, workspace_dir=ws_for_resolution,
                )
            except ValueError as exc:
                _log.warning("approval resolution failed sid=%s: %s", sid, exc)
                return JSONResponse(
                    {"ok": False, "error": "Approval request is invalid for current session state"},
                    status_code=409,
                )
            plan_error = pending_plan_approval_error(state) if approval_kind == "plan" else ""
            if plan_error:
                return JSONResponse({"ok": False, "error": plan_error}, status_code=409)
            transport_error = remote_tool_execution_error(state, request)
            if transport_error:
                return JSONResponse({"ok": False, "error": transport_error}, status_code=409)
            if not admission.reserve():
                    active_turns = snapshot_active_agent_turns()
                    max_turns = max_concurrent_agent_turns()
                    return JSONResponse(
                        {
                            "ok": False,
                            "error": "server_busy",
                            "active_agent_turns": active_turns,
                            "max_concurrent_turns": max_turns,
                            "message": format_server_busy_message(active_turns, max_turns),
                        },
                        status_code=503,
                    )
            attachments = await asyncio.to_thread(_save_uploads, sid=sid, files=files) if files else []
            staged = StagedApprovalTurn(state, owner_id=user_id) if approval_kind is not None else None
            if staged is not None:
                state = staged.draft
            if ws_for_resolution:
                apply_repository_context(state, ws_for_resolution)
            pin_turn_repository(state)
            _apply_workspace_context(state, workspace_context)
            _apply_local_project_skills(state, local_project_skills)
            if approval_kind is not None:
                if approval_kind in {"plan", "tool"}:
                    state["_mode"] = "execute"
                message = approval_command_message(approval_kind)

            expected_turn = prepare_chat_turn(
                state, message, attachments, owner_id=user_id, connection=connection, staged=staged,
            )
            if approval_kind == "plan" and not approve_pending_plan(state):
                return JSONResponse({"ok": False, "error": "plan approval changed"}, status_code=409)
            recovery_error = await persist_chat_admission(
                state, working_dir=ctx.working_dir, session_id=sid, expected_turn=expected_turn, staged=staged,
            )
            if staged is not None:
                state = staged.live
            if recovery_error is not None:
                signal_session_update(ctx, sid)
                return recovery_error
            if (state.get("_current_turn_uid"), state.get("_turn_token")) != expected_turn:
                return JSONResponse({"ok": False, "error": "turn changed before execution"}, status_code=409)
            if staged is not None:
                bind_client_model_connection(state, connection)
            signal_session_update(ctx, sid)

            turn_id = state.get("_current_turn_id")
            turn_id_value = turn_id if isinstance(turn_id, int) else None
            attach_session_checkpoint(ctx, sid, state)

            state["_progress_lines"] = []
            state["_file_changes"] = []
            state["_streaming_text"] = []
            state["_reasoning_stream_chunks"] = []
            _configure_remote_tool_execution(state, request)

            event_log = get_or_create_event_log(ctx, sid)
            event_log.clear()

            turn_loop = asyncio.get_event_loop()

            def _signal() -> None:
                turn_loop.call_soon_threadsafe(signal_session_update, ctx, sid)

            turn_resources(state).signal_sse = _signal
            progress_lines = state["_progress_lines"]

            def _append_progress(message_value: str) -> None:
                if progress_lines and progress_lines[-1] == message_value:
                    return
                progress_lines.append(message_value)
                _signal()

            turn_resources(state).on_progress = _append_progress
            admission.launch(
                ctx=ctx, session_id=sid, state=state, working_dir=ctx.working_dir,
                on_update=partial(signal_session_update, ctx, sid),
                expected_turn=expected_turn,
            )

            await persist_session(_save_session, ctx.working_dir, sid, state)
            signal_session_update(ctx, sid)

            response = JSONResponse(
                {
                    "ok": True,
                    "session_id": sid,
                    "turn_id": turn_id_value,
                    "turn_uid": state.get("_current_turn_uid"),
                    "event_offset": event_log.latest_offset(),
                }
            )
            if is_new:
                response.set_cookie("tars_session", sid, httponly=True, samesite="lax")
            return response
