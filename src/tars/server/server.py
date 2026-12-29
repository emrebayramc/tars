# ruff: noqa: E402
# Startup capture intentionally precedes workspace-aware imports.
from __future__ import annotations

import asyncio
import json
import logging
import uuid

# Capture operator launch configuration before importing the agent runtime.
from tars.execution_policy import freeze_startup_policy

freeze_startup_policy()

from tars.agentic.integrations.chrome_pairing_config import freeze_pairing_configuration

freeze_pairing_configuration()  # Capture before workspace-aware runtime imports.

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from tars.agentic.context.context_telemetry import context_inspector_payload
from tars.agentic.model.active_model_state import active_model_payload
from tars.agentic.usage._usage import usage_payload
from tars.chat_modes import (
    AUTO_CHAT_MODE,
    normalize_chat_mode,
    resolve_chat_mode,
)
from tars.server import agent_turns as _agent_turns
from tars.server import queued_turn_receipts as receipts
from tars.server.app_setup import build_app
from tars.server.approval_flow import record_plan_approval_blocked
from tars.server.async_session_io import persist_session
from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import (
    _save_uploads,
    _session_id,
    approve_pending_plan,
    clear_pending_plan,
    pending_plan_approval_error,
)
from tars.server.chat_stream_admission import (
    admission_error_event,
    admission_exception_event,
    admission_progress,
    start_chat_admission,
)
from tars.server.chat_turn_input import MessageText, prepare_chat_turn
from tars.server.confirmation import (
    approval_command_message,
    parse_approval_decision,
    resolve_approval,
)
from tars.server.objective_recovery_route import recovery_preflight_error
from tars.server.question_answers import (
    commit_question_resolution,
    parse_submitted_question_answers,
    resolve_pending_question_answers,
)
from tars.server.request_workspace import WorkspaceRequestError, validate_request_workspace
from tars.server.selected_next_action import selected_action_error_response
from tars.server.server_context import (
    get_or_create_state,
    request_user_id,
    signal_session_update,
)
from tars.server.server_factory import app_factory_from_environment
from tars.server.server_routes import register_app_routes
from tars.server.server_runner import run_server as run
from tars.server.server_support import _apply_local_project_skills, _apply_workspace_context
from tars.server.session_event_log import log_sse_event
from tars.server.session_listing import list_sessions as _list_sessions
from tars.server.session_store import save_session as _save_session
from tars.server.sse_responses import busy_response, chat_stream_response, done_response
from tars.server.staged_approval_turn import StagedApprovalTurn
from tars.server.stream_state import (
    _joined_reasoning_stream,
    _pending_tool_events,
    remote_tool_execution_error,
)
from tars.server.stream_terminal import (
    last_assistant_terminal_payload,
    terminal_error_event,
    terminal_payload_json,
)
from tars.server.task_panel import TaskPanelSnapshot
from tars.server.turn_acceptance_event import turn_accepted_event
from tars.server.turn_admission import admit_turn, draining_turn_response
from tars.server.turn_cancellation import (
    current_cancellation_commit,
    session_is_draining,
    wait_for_stream_terminal,
)
from tars.skills.runtime_state import skills_payload

_log = logging.getLogger("tars.server")
__all__ = ["make_app", "app_factory", "run"]


def make_app(*, working_dir: str) -> FastAPI:
    app, ctx = build_app(working_dir=working_dir)

    @app.post("/api/chat/stream")
    async def api_chat_stream(
        request: Request,
        message: MessageText = "",
        workspace_dir: str = Form(""),
        workspace_context: str = Form(""),
        local_project_skills: str = Form(""),
        session_id: str = Form(""),
        ide_context: str = Form(""),
        mode: str = Form(""),
        approval: str = Form(""),
        question_answers: str = Form(""),
        selected_next_action_source: str = Form(""),
        queued_message_id: str = Form(""),
        queue_origin_id: str = Form(""),
        files: list[UploadFile] = File(default_factory=list),
    ):
        from tars.server.client_provider_credentials import qwen_connection

        try:
            connection = qwen_connection(request)
            parsed_ide_context = json.loads(ide_context) if ide_context.strip() else None
            if parsed_ide_context is not None and not isinstance(parsed_ide_context, dict):
                raise ValueError("IDE context must be a JSON object")
            submitted_question_answers = parse_submitted_question_answers(question_answers)
            approval_decision = parse_approval_decision(approval)
        except ValueError as exc:
            return done_response({"ok": False, "text": str(exc), "session_id": session_id})
        target_sid = session_id.strip() or _session_id(request)
        user_id = request_user_id(
            request,
            default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID,
        )
        try:
            ws_for_resolution = validate_request_workspace(workspace_dir)
        except WorkspaceRequestError as exc:
            return done_response({
                "ok": False, "text": exc.detail, "session_id": session_id,
                "request_id": str(uuid.uuid4()),
                "rejected_queued_message_id": queued_message_id,
            })
        sid, state, _ = await asyncio.to_thread(
            get_or_create_state, ctx, sid=target_sid, user_id=user_id,
            workspace_dir=ws_for_resolution,
        )
        lock = ctx.locks[sid]
        draining = draining_turn_response(state, lock)
        if draining is not None:
            return draining

        async with admit_turn(lock, state=state, session_id=sid, turn_id=state.get("_current_turn_id")) as admission:
            prior_turn_id = receipts.accepted_queued_turn_id(state, queued_message_id)
            if prior_turn_id is not None:
                return receipts.duplicate_queued_response(sid, prior_turn_id, queued_message_id)

            recovery_error = recovery_preflight_error(state)
            if recovery_error is None and selected_next_action_source:
                recovery_error = await asyncio.to_thread(
                    selected_action_error_response, state, selected_next_action_source, message,
                    has_attachments=bool(files), has_answers=bool(question_answers),
                )
            if recovery_error is not None:
                return recovery_error

            try:
                approval_command_kind = resolve_approval(
                    state, approval_decision, message, workspace_dir=ws_for_resolution,
                )
            except ValueError as exc:
                return done_response({
                    "ok": False, "text": str(exc), "session_id": sid, "request_id": str(uuid.uuid4()),
                    "rejected_queued_message_id": queued_message_id,
                })

            transport_error = remote_tool_execution_error(state, request)
            if transport_error:
                return JSONResponse({"ok": False, "error": transport_error}, status_code=409)

            pending_plan = state.get("_pending_plan")
            try:
                resolved_question_answers = resolve_pending_question_answers(
                    state,
                    submitted_question_answers,
                    message,
                )
            except ValueError as exc:
                return done_response({"ok": False, "text": str(exc), "session_id": sid})

            if approval_command_kind == "plan":
                plan_error = pending_plan_approval_error(state)
                if plan_error:
                    blocked_message = record_plan_approval_blocked(
                        state, approval_command_message("plan"), plan_error,
                    )
                    await persist_session(_save_session, working_dir, sid, state)
                    signal_session_update(ctx, sid)
                    return done_response({"ok": False, "text": blocked_message, "session_id": sid})

            if not admission.reserve():
                active_turns = _agent_turns.snapshot_active_agent_turns()
                max_turns = _agent_turns.max_concurrent_agent_turns()
                busy_payload = {
                    "text": _agent_turns.format_server_busy_message(active_turns, max_turns),
                    "session_id": sid,
                    "mode": state.get("_mode", "execute"),
                    "error": "server_busy",
                    "active_agent_turns": active_turns,
                    "max_concurrent_turns": max_turns,
                }

                return busy_response(busy_payload)

            attachments = await asyncio.to_thread(_save_uploads, sid=sid, files=files) if files else []
            staged = (
                StagedApprovalTurn(state, owner_id=user_id)
                if approval_command_kind is not None else None
            )
            if staged is not None:
                state = staged.draft
            if ws_for_resolution:
                state["working_dir"] = ws_for_resolution
            _apply_workspace_context(state, workspace_context)
            _apply_local_project_skills(state, local_project_skills)

            requested_mode = normalize_chat_mode(mode, default=AUTO_CHAT_MODE)
            state["_mode_picker"] = requested_mode
            if resolved_question_answers and requested_mode == AUTO_CHAT_MODE:
                prior_mode = str(state.get("_mode") or "execute")
                state["_mode"] = (
                    prior_mode
                    if prior_mode in {"execute", "plan", "investigate", "video"}
                    else "execute"
                )
            else:
                state["_mode"] = resolve_chat_mode(message, state, requested_mode=requested_mode)
            if approval_command_kind is None and isinstance(pending_plan, dict):
                clear_pending_plan(state)
            if parsed_ide_context is not None:
                state["_ide_context"] = parsed_ide_context

            if resolved_question_answers:
                commit_question_resolution(state, resolved_question_answers)
            if approval_command_kind in {"plan", "tool"}:
                state["_mode"] = "execute"
            turn_message = (
                approval_command_message(approval_command_kind)
                if approval_command_kind
                else message
            )
            expected_turn = prepare_chat_turn(
                state, turn_message, attachments, owner_id=user_id, connection=connection, staged=staged,
                question_answers=resolved_question_answers,
                selected_next_action_source=selected_next_action_source,
            )
            if approval_command_kind == "plan" and not approve_pending_plan(state):
                return JSONResponse({"ok": False, "error": "plan approval changed"}, status_code=409)
            turn_id = state.get("_current_turn_id")
            sse_wake = asyncio.Event()
            startup = start_chat_admission(
                admission, ctx=ctx, state=state, session_id=sid, working_dir=working_dir,
                user_id=user_id, expected_turn=expected_turn, staged=staged,
                connection=connection, request=request, message_id=queued_message_id,
                origin_id=queue_origin_id, sse_wake=sse_wake,
            )
            if staged is not None:
                state = staged.live

        async def event_generator():
            async for event in admission_progress(startup, sid, state):
                yield event
            try:
                admitted = startup.result()
            except Exception as exc:
                yield admission_exception_event(
                    exc, state, session_id=sid, turn_id=turn_id, turn_uid=expected_turn[0],
                )
                return
            if isinstance(admitted, JSONResponse):
                yield admission_error_event(
                    admitted, session_id=sid, turn_uid=expected_turn[0],
                    message_id=queued_message_id,
                )
                return
            future, completion_task = admitted
            poll_interval = 0.15
            last_progress_offset = 0
            last_text_offset = 0
            last_reasoning_char_offset = 0
            last_commentary_offset = 0
            last_file_change_offset = 0
            task_panel = TaskPanelSnapshot()
            last_context_inspector_version = 0
            last_skills_version = 0
            last_active_model_version = 0
            last_usage_version = 0
            delivered_tool_call_ids = set()

            def _yield_logged(event: dict[str, str]):
                log_sse_event(ctx, sid, event)
                return event

            async def _drain_buffers():
                nonlocal last_progress_offset, last_text_offset, last_reasoning_char_offset
                nonlocal last_commentary_offset
                nonlocal last_file_change_offset
                nonlocal last_context_inspector_version, last_skills_version
                nonlocal last_active_model_version, last_usage_version
                progress_lines = state.get("_progress_lines") or []
                commentary_events = list(state.get("_commentary_events") or [])
                for item in commentary_events[last_commentary_offset:]:
                    yield _yield_logged({"event": "commentary", "data": json.dumps(item)})
                last_commentary_offset = len(commentary_events)
                if len(progress_lines) > last_progress_offset:
                    for line in progress_lines[last_progress_offset:]:
                        yield _yield_logged(
                            {"event": "progress", "data": json.dumps({"text": line})}
                        )
                    last_progress_offset = len(progress_lines)
                text_chunks = state.get("_streaming_text") or []
                if len(text_chunks) > last_text_offset:
                    batch = "".join(text_chunks[last_text_offset:])
                    last_text_offset = len(text_chunks)
                    yield _yield_logged(
                        {"event": "text_delta", "data": json.dumps({"delta": batch})}
                    )
                reasoning_joined = _joined_reasoning_stream(state)
                if len(reasoning_joined) < last_reasoning_char_offset:
                    last_reasoning_char_offset = 0
                if len(reasoning_joined) > last_reasoning_char_offset:
                    batch = reasoning_joined[last_reasoning_char_offset:]
                    last_reasoning_char_offset = len(reasoning_joined)
                    yield _yield_logged(
                        {"event": "reasoning_delta", "data": json.dumps({"delta": batch})}
                    )
                file_changes = state.get("_file_changes") or []
                if len(file_changes) > last_file_change_offset:
                    for file_change in file_changes[last_file_change_offset:]:
                        yield _yield_logged(
                            {"event": "fileChanged", "data": json.dumps(file_change)}
                        )
                    last_file_change_offset = len(file_changes)
                task_event = task_panel.event(state)
                if task_event is not None:
                    yield _yield_logged(task_event)
                context_version = int(state.get("_context_inspector_version") or 0)
                if context_version > last_context_inspector_version:
                    last_context_inspector_version = context_version
                    yield _yield_logged(
                        {
                            "event": "contextUpdate",
                            "data": json.dumps(context_inspector_payload(state)),
                        }
                    )
                skills_version = int(state.get("_skills_version") or 0)
                if skills_version > last_skills_version:
                    last_skills_version = skills_version
                    yield _yield_logged(
                        {"event": "skillUpdate", "data": json.dumps(skills_payload(state))}
                    )
                active_model_version = int(state.get("_active_model_version") or 0)
                if active_model_version > last_active_model_version:
                    last_active_model_version = active_model_version
                    yield _yield_logged(
                        {"event": "modelUpdate", "data": json.dumps(active_model_payload(state))}
                    )
                usage_version = int(state.get("_usage_version") or 0)
                if usage_version > last_usage_version:
                    last_usage_version = usage_version
                    yield _yield_logged(
                        {"event": "usageUpdate", "data": json.dumps(usage_payload(state))}
                    )

            try:
                yield _yield_logged(turn_accepted_event(
                    sid, turn_id, queued_message_id, turn_uid=expected_turn[0],
                ))
                ping_counter = 0
                while not future.done() and current_cancellation_commit(state, turn_id) is None:
                    commentary_events = list(state.get("_commentary_events") or [])
                    for item in commentary_events[last_commentary_offset:]:
                        yield _yield_logged({"event": "commentary", "data": json.dumps(item)})
                    last_commentary_offset = len(commentary_events)
                    progress_lines = state.get("_progress_lines") or []
                    if len(progress_lines) > last_progress_offset:
                        new_lines = progress_lines[last_progress_offset:]
                        last_progress_offset = len(progress_lines)
                        for line in new_lines:
                            yield _yield_logged(
                                {"event": "progress", "data": json.dumps({"text": line})}
                            )
                        ping_counter = 0

                    text_chunks = state.get("_streaming_text") or []
                    if len(text_chunks) > last_text_offset:
                        batch = "".join(text_chunks[last_text_offset:])
                        last_text_offset = len(text_chunks)
                        yield _yield_logged(
                            {"event": "text_delta", "data": json.dumps({"delta": batch})}
                        )
                        ping_counter = 0

                    reasoning_joined = _joined_reasoning_stream(state)
                    if len(reasoning_joined) < last_reasoning_char_offset:
                        last_reasoning_char_offset = 0
                    if len(reasoning_joined) > last_reasoning_char_offset:
                        rb = reasoning_joined[last_reasoning_char_offset:]
                        last_reasoning_char_offset = len(reasoning_joined)
                        yield _yield_logged(
                            {"event": "reasoning_delta", "data": json.dumps({"delta": rb})}
                        )
                        ping_counter = 0

                    pending_events = _pending_tool_events(state, delivered_tool_call_ids)
                    if pending_events:
                        for pending_event in pending_events:
                            yield _yield_logged(pending_event)
                        ping_counter = 0

                    if ping_counter > 0 and ping_counter % 10 == 0:
                        yield _yield_logged(
                            {"event": "ping", "data": json.dumps({"ts": ping_counter})}
                        )
                    ping_counter += 1

                    file_changes = state.get("_file_changes") or []
                    if len(file_changes) > last_file_change_offset:
                        for file_change in file_changes[last_file_change_offset:]:
                            yield _yield_logged(
                                {"event": "fileChanged", "data": json.dumps(file_change)}
                            )
                        last_file_change_offset = len(file_changes)

                    task_event = task_panel.event(state)
                    if task_event is not None:
                        yield _yield_logged(task_event)
                        ping_counter = 0

                    context_version = int(state.get("_context_inspector_version") or 0)
                    if context_version > last_context_inspector_version:
                        last_context_inspector_version = context_version
                        yield _yield_logged(
                            {
                                "event": "contextUpdate",
                                "data": json.dumps(context_inspector_payload(state)),
                            }
                        )
                        ping_counter = 0

                    skills_version = int(state.get("_skills_version") or 0)
                    if skills_version > last_skills_version:
                        last_skills_version = skills_version
                        yield _yield_logged(
                            {
                                "event": "skillUpdate",
                                "data": json.dumps(skills_payload(state)),
                            }
                        )
                        ping_counter = 0

                    active_model_version = int(state.get("_active_model_version") or 0)
                    if active_model_version > last_active_model_version:
                        last_active_model_version = active_model_version
                        yield _yield_logged(
                            {
                                "event": "modelUpdate",
                                "data": json.dumps(active_model_payload(state)),
                            }
                        )
                        ping_counter = 0

                    usage_version = int(state.get("_usage_version") or 0)
                    if usage_version > last_usage_version:
                        last_usage_version = usage_version
                        yield _yield_logged(
                            {
                                "event": "usageUpdate",
                                "data": json.dumps(usage_payload(state)),
                            }
                        )
                        ping_counter = 0

                    sse_wake.clear()
                    try:
                        await asyncio.wait_for(sse_wake.wait(), timeout=poll_interval)
                    except TimeoutError:
                        pass

                if state.get("_current_turn_uid") == expected_turn[0]:
                    async for event in _drain_buffers():
                        yield event

                completion_error = await wait_for_stream_terminal(state, turn_id, completion_task)
                turn_identity = {"_current_turn_id": turn_id, "_current_turn_uid": expected_turn[0]}
                if completion_error is not None:
                    yield _yield_logged(terminal_error_event(turn_identity, completion_error))
                    return

                result_data = last_assistant_terminal_payload(
                    state=state,
                    session_id=sid,
                    sessions=await asyncio.to_thread(
                        _list_sessions, working_dir=working_dir,
                        project_dir=None, user_id=user_id,
                    ),
                    turn_id=turn_id if isinstance(turn_id, int) else None,
                )
                if result_data is None:
                    if state.get("_current_turn_uid") == expected_turn[0] and state.get("_turn_in_flight"):
                        # End the transport without a terminal event; the IDE hands off to watch.
                        return
                    error = "Turn finished without a saved response."
                    yield _yield_logged(terminal_error_event(turn_identity, str(error)))
                    return

                result_data["session_draining"] = session_is_draining(state, lock)
                yield _yield_logged(
                    {
                        "event": "done",
                        "data": terminal_payload_json(
                            result_data,
                            fallback_text=str(result_data["text"]),
                            session_id=sid,
                            mode=state.get("_mode", "execute"),
                        ),
                    }
                )
                return
            finally:
                if not completion_task.done():
                    completion_task.add_done_callback(lambda _task: None)

        return chat_stream_response(event_generator(), sid, _log)

    register_app_routes(app, ctx)
    return app


def app_factory() -> FastAPI:
    return app_factory_from_environment(make_app)
