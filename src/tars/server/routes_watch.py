"""Session-watch SSE and authenticated client-model recovery."""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from tars.agentic.context.context_telemetry import context_inspector_payload
from tars.agentic.model.active_model_state import active_model_payload
from tars.agentic.usage._usage import usage_payload
from tars.server.auth import LOCAL_USER_ID
from tars.server.server_context import (
    ServerContext,
    get_or_create_state,
    get_session_event,
    request_user_id,
    request_workspace_dir,
)
from tars.server.session_event_log import get_or_create_event_log
from tars.server.session_listing import list_sessions
from tars.server.session_store import session_matches_request, session_path
from tars.server.stream_state import (
    _joined_reasoning_stream,
    _joined_streaming_text,
    _live_progress_lines,
    _non_negative_int,
    _pending_tool_events,
)
from tars.server.stream_terminal import terminal_assistant_payload_if_ready, terminal_error_event
from tars.server.task_panel import TaskPanelSnapshot
from tars.server.turn_admission import pending_chat_admission
from tars.server.turn_cancellation import session_is_draining
from tars.skills.runtime_state import skills_payload

_log = logging.getLogger("tars.server")


def register_watch_route(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/sessions/{session_id}/watch")
    async def api_sessions_watch(session_id: str, request: Request):
        workspace_dir = request_workspace_dir(request)
        if session_id not in ctx.sessions:
            path = session_path(working_dir=ctx.working_dir, session_id=session_id)
            if not path.exists():
                return JSONResponse({"error": "session not found"}, status_code=404)
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        _, state, _ = await asyncio.to_thread(
            get_or_create_state, ctx,
            sid=session_id,
            user_id=user_id,
            workspace_dir=workspace_dir,
            enforce_ownership=False,
        )
        if not session_matches_request(state, user_id=user_id):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        from tars.server.client_model_recovery import (
            bind_client_model_connection,
            client_model_connection_needed,
            client_model_resume_suspended,
            client_model_selected,
            resume_with_client_model_connection,
        )

        connection = None
        if state.get("_turn_in_flight") and client_model_selected(state):
            from tars.server.client_provider_credentials import qwen_connection

            try:
                connection = qwen_connection(request)
            except ValueError as exc:
                _log.warning("invalid provider credentials on watch sid=%s: %s", session_id, exc)
                return JSONResponse({"error": "Invalid provider credentials"}, status_code=400)
            if connection and client_model_connection_needed(state):
                bind_client_model_connection(state, dict(connection))

        async def resume_when_ready() -> None:
            if (connection and client_model_resume_suspended(state)
                    and not state.get("_recovery_resume_active")
                    and await asyncio.to_thread(
                        resume_with_client_model_connection, ctx, session_id, state,
                        connection, signal_loop=asyncio.get_running_loop(),
                    )):
                from tars.server.server_context import signal_session_update

                signal_session_update(ctx, session_id)

        takeover = str(request.query_params.get("takeover") or "").lower() in {"1", "true", "yes"}
        unbound_recovery = (
            state.get("_remote_executor_tools_turn_uid") != state.get("_current_turn_uid")
        )
        if (takeover or unbound_recovery) and state.get("_remote_execution_required") and (
            state.get("_turn_in_flight") or state.get("_tool_calls_pending")
        ):
            from tars.remote_execution_capabilities import (
                REMOTE_TOOLS_HEADER,
                bind_remote_tools,
                parse_remote_tools,
            )
            from tars.server.stream_state import remote_tool_execution_error

            error = remote_tool_execution_error(state, request)
            if error:
                return JSONResponse({"error": error}, status_code=409)
            tools = parse_remote_tools(request.headers.get(REMOTE_TOOLS_HEADER))
            pending = state.get("_tool_calls_pending") or []
            missing = {
                str(call.get("name") or "")
                for batch in pending if isinstance(batch, list)
                for call in batch if isinstance(call, dict)
                and str(call.get("name") or "") not in tools
            }
            if missing:
                return JSONResponse(
                    {"error": "executor cannot take over pending tools: " + ", ".join(sorted(missing))},
                    status_code=409,
                )
            bind_remote_tools(state, request.headers.get(REMOTE_TOOLS_HEADER))
        follow_session = request.query_params.get("follow") == "1"

        event = get_session_event(ctx, session_id)
        initial_len = len(state.get("history", []))
        last_evidence_rounds = len(state.get("_turn_evidence_rounds") or [])
        initial_context_version = int(state.get("_context_inspector_version") or 0)
        initial_skills_version = int(state.get("_skills_version") or 0)
        initial_active_model_version = int(state.get("_active_model_version") or 0)
        initial_usage_version = int(state.get("_usage_version") or 0)

        async def watch_generator():
            nonlocal last_evidence_rounds
            last_known_len = initial_len
            last_progress_offset = _non_negative_int(request.query_params.get("progress_offset"))
            last_progress_lines: list[str] | None = None
            last_file_change_offset = _non_negative_int(
                request.query_params.get("file_change_offset")
            )
            last_text_offset = _non_negative_int(request.query_params.get("text_char_offset"))
            last_reasoning_char_offset = _non_negative_int(
                request.query_params.get("reasoning_char_offset")
            )
            last_commentary_offset = _non_negative_int(
                request.query_params.get("commentary_offset")
            )
            task_panel = TaskPanelSnapshot()
            last_context_inspector_version = initial_context_version
            last_skills_version = initial_skills_version
            last_active_model_version = initial_active_model_version
            last_usage_version = initial_usage_version
            delivered_tool_call_ids: set[str] = set()
            last_terminal: tuple[str, str] | None = None
            last_draining: bool | None = None
            last_turn_uid = str(state.get("_current_turn_uid") or "")
            if follow_session:
                # Re-send current side-panel state after a snapshot/reconnect;
                # these updates do not have text-style replay offsets.
                last_evidence_rounds = -1
                last_context_inspector_version = last_skills_version = -1
                last_active_model_version = last_usage_version = -1
                # Numeric offsets are meaningful only within the observed turn.
                if request.query_params.get("turn_uid") != last_turn_uid or not last_turn_uid:
                    last_progress_offset = 0
                    last_file_change_offset = 0
                    last_text_offset = 0
                    last_reasoning_char_offset = 0
                    last_commentary_offset = 0
                yield {
                    "event": "watch_ready",
                    "data": json.dumps({
                        "follow": True,
                        "turn_uid": last_turn_uid,
                        "history_length": last_known_len,
                    }),
                }
            raw_event_offset = request.query_params.get("event_offset")
            if raw_event_offset is not None and pending_chat_admission(state) is None:
                event_log = get_or_create_event_log(ctx, session_id)
                event_offset = _non_negative_int(raw_event_offset)
                for replayed in event_log.replay(event_offset):
                    yield {"event": replayed.event, "data": replayed.data}

            def watch_sessions() -> list[dict[str, str]]:
                return list_sessions(
                    working_dir=ctx.working_dir,
                    project_dir=None,
                    user_id=user_id,
                )

            while True:
                if follow_session and (
                    state.get("_session_deleted") or ctx.sessions.get(session_id) is not state
                ):
                    return
                admission = pending_chat_admission(state)
                if admission is not None:
                    event.clear()
                    yield {
                        "event": "admission_progress",
                        "data": json.dumps({"text": admission.progress_text()}),
                    }
                    try:
                        await asyncio.wait_for(event.wait(), timeout=10)
                    except TimeoutError:
                        pass
                    continue
                await resume_when_ready()
                turn_uid = str(state.get("_current_turn_uid") or "")
                if follow_session and turn_uid != last_turn_uid:
                    last_turn_uid = turn_uid
                    last_terminal = None
                    last_progress_offset = last_file_change_offset = last_text_offset = 0
                    last_reasoning_char_offset = last_commentary_offset = 0
                    last_progress_lines = []
                    last_evidence_rounds = 0
                    last_context_inspector_version = last_skills_version = 0
                    last_active_model_version = last_usage_version = 0
                    delivered_tool_call_ids.clear()
                    task_panel = TaskPanelSnapshot()
                    last_known_len = len(state.get("history") or [])
                    yield {
                        "event": "turn_changed",
                        "data": json.dumps({
                            "turn_uid": turn_uid,
                            "history_length": last_known_len,
                        }),
                    }
                commentary_events = list(state.get("_commentary_events") or [])
                if len(commentary_events) < last_commentary_offset:
                    last_commentary_offset = 0
                for item in commentary_events[last_commentary_offset:]:
                    yield {"event": "commentary", "data": json.dumps(item)}
                last_commentary_offset = len(commentary_events)
                progress_lines = _live_progress_lines(state)
                if last_progress_lines is None:
                    last_progress_lines = progress_lines[:last_progress_offset]
                if progress_lines != last_progress_lines:
                    shared_prefix_length = 0
                    for previous, current in zip(last_progress_lines, progress_lines):
                        if previous != current:
                            break
                        shared_prefix_length += 1
                    for line in progress_lines[shared_prefix_length:]:
                        yield {"event": "progress", "data": json.dumps({"text": line})}
                last_progress_lines = progress_lines
                last_progress_offset = len(progress_lines)

                streaming_text = _joined_streaming_text(state)
                if len(streaming_text) > last_text_offset:
                    batch = streaming_text[last_text_offset:]
                    yield {"event": "text_delta", "data": json.dumps({"delta": batch})}
                    last_text_offset = len(streaming_text)

                reasoning_text = _joined_reasoning_stream(state)
                if len(reasoning_text) < last_reasoning_char_offset:
                    last_reasoning_char_offset = 0
                if len(reasoning_text) > last_reasoning_char_offset:
                    batch = reasoning_text[last_reasoning_char_offset:]
                    yield {"event": "reasoning_delta", "data": json.dumps({"delta": batch})}
                    last_reasoning_char_offset = len(reasoning_text)

                file_changes = state.get("_file_changes") or []
                if len(file_changes) > last_file_change_offset:
                    for file_change in file_changes[last_file_change_offset:]:
                        yield {"event": "fileChanged", "data": json.dumps(file_change)}
                    last_file_change_offset = len(file_changes)

                for pending_event in _pending_tool_events(state, delivered_tool_call_ids):
                    yield pending_event

                history = state.get("history", [])
                current_len = len(history)
                if current_len > last_known_len:
                    last_entry = history[-1]
                    preview = str(last_entry.get("content", ""))[:120]
                    yield {
                        "event": "update",
                        "data": json.dumps(
                            {
                                "history_length": current_len,
                                "last_role": last_entry.get("role", ""),
                                "last_content": str(last_entry.get("content", "")),
                                "last_preview": preview,
                            }
                        ),
                    }
                    last_known_len = current_len
                    if not follow_session:
                        last_progress_offset = 0
                        last_progress_lines = []
                        last_file_change_offset = 0
                        last_text_offset = 0
                        last_reasoning_char_offset = 0

                evidence_rounds = len(state.get("_turn_evidence_rounds") or [])
                if evidence_rounds > last_evidence_rounds:
                    last_evidence_rounds = evidence_rounds
                    yield {
                        "event": "turn_evidence",
                        "data": json.dumps({"rounds": evidence_rounds}),
                    }

                task_event = task_panel.event(state)
                if task_event is not None:
                    yield task_event

                context_version = int(state.get("_context_inspector_version") or 0)
                if context_version > last_context_inspector_version:
                    last_context_inspector_version = context_version
                    yield {
                        "event": "contextUpdate",
                        "data": json.dumps(context_inspector_payload(state)),
                    }

                skills_version = int(state.get("_skills_version") or 0)
                if skills_version > last_skills_version:
                    last_skills_version = skills_version
                    yield {"event": "skillUpdate", "data": json.dumps(skills_payload(state))}

                active_model_version = int(state.get("_active_model_version") or 0)
                if active_model_version > last_active_model_version:
                    last_active_model_version = active_model_version
                    yield {
                        "event": "modelUpdate",
                        "data": json.dumps(active_model_payload(state)),
                    }

                usage_version = int(state.get("_usage_version") or 0)
                if usage_version > last_usage_version:
                    last_usage_version = usage_version
                    yield {"event": "usageUpdate", "data": json.dumps(usage_payload(state))}

                draining = session_is_draining(state, ctx.locks.get(session_id))
                persistence_error = state.get("_terminal_persistence_error")
                if persistence_error:
                    error_event = terminal_error_event(state, persistence_error)
                    terminal_key = ("error", error_event["data"])
                    if terminal_key != last_terminal:
                        last_terminal = terminal_key
                        yield error_event
                    if not follow_session:
                        return
                else:
                    payload = terminal_assistant_payload_if_ready(
                        state=state,
                        session_id=session_id,
                        sessions=[],
                    )
                    if payload:
                        terminal_key = ("done", json.dumps(payload, sort_keys=True))
                        if terminal_key != last_terminal:
                            last_terminal = terminal_key
                            payload["sessions"] = watch_sessions()
                            payload["session_draining"] = draining
                            yield {"event": "done", "data": json.dumps(payload)}
                        if not follow_session:
                            return

                if follow_session and draining != last_draining:
                    last_draining = draining
                    yield {"event": "session_drain", "data": json.dumps({"draining": draining})}

                if progress_lines and (not follow_session or state.get("_turn_in_flight")):
                    await asyncio.sleep(0.5)
                    continue

                event.clear()
                try:
                    await asyncio.wait_for(event.wait(), timeout=2)
                except TimeoutError:
                    if _live_progress_lines(state):
                        continue
                    yield {"event": "ping", "data": ""}

        async def captured_watch_generator():
            try:
                async for stream_event in watch_generator():
                    yield stream_event
            except Exception:
                _log.exception("uncaught session watch stream exception for %s", session_id)
                raise

        return EventSourceResponse(captured_watch_generator(), ping=15)
