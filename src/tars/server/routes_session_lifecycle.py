from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from tars.agentic.context.context_telemetry import context_inspector_payload
from tars.agentic.model.active_model_state import active_model_payload
from tars.agentic.objective.objective_compatibility import compatibility_snapshot
from tars.agentic.usage._usage import usage_payload
from tars.server import session_list_channel
from tars.server.chat_state import _now_utc
from tars.server.queued_turn_receipts import accepted_queue_origin_ids, accepted_queued_message_ids
from tars.server.repository_context import apply_repository_context
from tars.server.request_workspace import WorkspaceRequestError, validate_request_workspace
from tars.server.routes_repositories import repositories_payload
from tars.server.server_context import (
    ServerContext,
    attach_session_checkpoint,
    get_or_create_state,
)
from tars.server.session_history_delta import build_history_sync
from tars.server.session_listing import invalidate_session_list_cache
from tars.server.session_route_helpers import (
    coerce_selected_session_id,
    list_sessions_for_user,
    load_session_state_for_owner_check,
    resolve_user,
    session_list_with_selected,
)
from tars.server.session_store import load_session as _load_session
from tars.server.session_store import save_session as _save_session
from tars.server.session_store import (
    session_matches_request,
    session_owner,
    session_persistence_authority,
    session_save_lock,
)
from tars.server.session_store import session_path as _session_path
from tars.server.session_view import session_turns_view
from tars.server.stream_state import _live_stream_snapshot
from tars.server.turn_cancellation import session_is_draining
from tars.skills.runtime_state import skills_payload

_log = logging.getLogger("tars.server")


async def _hydrate_selected_session(
    ctx: ServerContext,
    *,
    sid: str,
    user_id: str,
    workspace_dir: str | None,
) -> tuple[str, dict[str, Any], bool]:
    """Resolve a session for `/api/sessions/select` without stalling the loop.

    A cold select reads and parses the session file and waits on
    `startup_reconcile_complete`, both synchronous. Doing that inside an
    `async def` route froze the whole backend — health checks, the sidebar
    listing, and every open watch stream — for as long as the load took.
    `get_or_create_state` serializes concurrent hydration of the same id
    internally. Even a live state can need synchronous healing or runtime
    binding, so resolve it in a worker rather than waiting on the event loop.
    """
    return await asyncio.to_thread(
        get_or_create_state,
        ctx,
        sid=sid,
        user_id=user_id,
        workspace_dir=workspace_dir,
    )


def _hydrate_retry_session(ctx, session_id, user_id):
    """A retry may hydrate existing data, never resurrect a deleted session."""
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.server.approval_admission_recovery import restore_unstarted_approval

    startup = getattr(ctx, "startup_reconcile_complete", None)
    if startup is not None:
        startup.wait()
    with session_save_lock(session_id):
        candidate = load_session_state_for_owner_check(ctx, session_id)
        if candidate is None or not session_matches_request(candidate, user_id=user_id):
            raise ObjectiveRuntimeError("stale_session", "session was deleted or replaced")
        state = ctx.sessions.get(session_id)
        if state is None:
            state = _load_session(working_dir=ctx.working_dir, session_id=session_id)
            restore_unstarted_approval(state)
            ctx.sessions[session_id] = state
            attach_session_checkpoint(ctx, session_id, state)
        elif "_objective_storage_provider" not in state:
            attach_session_checkpoint(ctx, session_id, state)
        return state


def _persist_retry_result(ctx, session_id, state, revision):
    """Revalidate around persistence without locking out remote receipts during staging."""
    with session_persistence_authority(state) as allowed:
        if not allowed:
            return JSONResponse(
                {"ok": False, "error": "session was deleted or replaced"}, status_code=409,
            )
    _save_session(working_dir=ctx.working_dir, session_id=session_id, state=state)
    with session_persistence_authority(state) as allowed:
        if not allowed:
            return JSONResponse(
                {"ok": False, "error": "session was deleted or replaced"}, status_code=409,
            )
    return JSONResponse({"ok": True, "revision": revision})


async def _fork_source_snapshot(
    ctx: ServerContext,
    *,
    session_id: str,
    source: dict[str, Any],
) -> dict[str, Any]:
    """Load a durable fork snapshot without contending with a live turn.

    Session files are committed by atomic rename, so loading them in a worker
    gives the fork a consistent completed checkpoint without holding the
    source's turn lock. If a turn is active, its user message and turn record
    can already be checkpointed; remove those records from the snapshot rather
    than delaying the live turn.
    """
    snapshot = await asyncio.to_thread(
        _load_session, working_dir=ctx.working_dir, session_id=session_id
    )
    source_lock = ctx.locks.get(session_id)
    active_turn_id = source.get("_running_turn_id")
    if not isinstance(active_turn_id, int) and source.get("_turn_in_flight"):
        active_turn_id = source.get("_current_turn_id")
    if not (source_lock and source_lock.locked()) and active_turn_id is None:
        return snapshot
    if not isinstance(active_turn_id, int):
        return snapshot

    snapshot["history"] = [
        message
        for message in snapshot.get("history") or []
        if not isinstance(message, dict) or message.get("turn_id") != active_turn_id
    ]
    snapshot["turns"] = [
        turn
        for turn in snapshot.get("turns") or []
        if not isinstance(turn, dict) or turn.get("id") != active_turn_id
    ]
    for key in (
        "_turn_evidence_rounds_by_turn",
        "_tool_evidence_by_turn",
        "_external_invocation_evidence_by_source_call",
        "_shell_execution_by_source_call",
        "_context_inspector_by_turn",
        "_tool_pack_hydration_by_turn",
        "_prompt_snapshots_by_turn",
        "_turn_chain_telemetry_by_turn",
        "_remote_tool_execution_by_turn",
    ):
        values = snapshot.get(key)
        if isinstance(values, dict):
            values.pop(str(active_turn_id), None)
            values.pop(active_turn_id, None)
    completed_turn_ids = [
        turn.get("id")
        for turn in snapshot["turns"]
        if isinstance(turn, dict) and isinstance(turn.get("id"), int)
    ]
    if completed_turn_ids:
        snapshot["_current_turn_id"] = completed_turn_ids[-1]
    else:
        snapshot.pop("_current_turn_id", None)
    for key in (
        "_current_turn_uid",
        "_turn_evidence_rounds",
        "assistant_text",
        "user_text",
        "user_text_norm",
        "action",
        "action_input",
        "pending_tool",
        "_pending_plan",
        "_pending_batch",
        "_pending_messages",
    ):
        snapshot.pop(key, None)
    return snapshot


def register_session_lifecycle_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/session-models")
    def api_session_models(request: Request) -> JSONResponse:
        from tars.agentic.model.session_model import available_session_models
        from tars.server.client_provider_credentials import qwen_connection

        try:
            connection = qwen_connection(request)
        except ValueError as exc:
            _log.warning("invalid provider credentials for session-models: %s", exc)
            return JSONResponse({"error": "Invalid provider credentials"}, status_code=400)
        return JSONResponse({"models": available_session_models(connection)})

    @app.post("/api/sessions/new")
    async def api_sessions_new(request: Request) -> JSONResponse:
        user_id = resolve_user(ctx, request)
        raw_body = await request.body()
        try:
            body: dict[str, Any] = json.loads(raw_body) if raw_body.strip() else {}
        except ValueError:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        try:
            workspace_dir = validate_request_workspace(body.get("workspace_dir")) or ""
        except WorkspaceRequestError as exc:
            return JSONResponse({"ok": False, "error": exc.detail}, status_code=400)
        from tars.agentic.model.session_model import normalize_session_model, set_session_model
        from tars.server.client_provider_credentials import qwen_connection

        try:
            connection = qwen_connection(request)
            selected_model = normalize_session_model(body.get("model"), connection)
        except ValueError as exc:
            _log.warning("invalid session model configuration: %s", exc)
            return JSONResponse({"ok": False, "error": "Invalid model or provider configuration"}, status_code=400)
        from tars import model_provider

        sid, state, _ = await asyncio.to_thread(
            get_or_create_state,
            ctx,
            sid=None,
            user_id=user_id,
            workspace_dir=workspace_dir or None,
        )
        set_session_model(state, selected_model, connection)
        if workspace_dir:
            apply_repository_context(state, workspace_dir)
            state["user_id"] = user_id
        from tars.llm_request_capture import request_capture

        async with ctx.locks[sid]:
            await asyncio.to_thread(
                _save_session, working_dir=ctx.working_dir, session_id=sid, state=state,
            )
            invalidate_session_list_cache()
            session_list_channel.publish(sid)
            try:
                await asyncio.to_thread(
                    model_provider.probe_model_connection, selected_model,
                    request_capture=request_capture(state, "model_readiness", include_turn=False),
                    supplied=connection if selected_model.startswith("qwencloud/") else None,
                )
            except (model_provider.APIError, model_provider.ModelConfigurationError) as exc:
                _log.warning("model readiness check failed for %s: %s", selected_model, exc)
                error = f"Model readiness check failed for {selected_model}."
                state["history"].append({
                    "role": "assistant", "content": error, "tag": "system/model_readiness",
                })
                await asyncio.to_thread(
                    _save_session, working_dir=ctx.working_dir, session_id=sid, state=state,
                )
                response = JSONResponse({
                    "ok": False, "error_type": "model_readiness_failed", "error": error,
                    "session_id": sid, "model": state.get("_session_model") or "",
                    "history": state["history"],
                }, status_code=503)
                response.set_cookie("tars_session", sid, httponly=True, samesite="lax")
                return response
            await asyncio.to_thread(
                _save_session, working_dir=ctx.working_dir, session_id=sid, state=state,
            )
        response = JSONResponse({
            "ok": True,
            "session_id": sid,
            "model": state.get("_session_model") or "",
        })
        response.set_cookie("tars_session", sid, httponly=True, samesite="lax")
        return response

    @app.post("/api/sessions/{session_id}/model")
    async def api_sessions_set_model(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        user_id = resolve_user(ctx, request)
        state = await asyncio.to_thread(load_session_state_for_owner_check, ctx, session_id)
        if state is None:
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        if not session_matches_request(state, user_id=user_id, workspace_dir=None):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        lock = ctx.locks.setdefault(session_id, asyncio.Lock())
        if lock.locked():
            return JSONResponse(
                {"ok": False, "error": "session has an active turn"}, status_code=409
            )
        from tars import model_provider
        from tars.agentic.model.session_model import change_session_model, normalize_session_model
        from tars.llm_request_capture import request_capture
        from tars.server.client_provider_credentials import qwen_connection

        async with lock:
            state = await asyncio.to_thread(_hydrate_retry_session, ctx, session_id, user_id)
            if any(state.get(key) for key in (
                "_recovery_resume_active", "_running_turn_id", "_turn_in_flight",
            )):
                return JSONResponse(
                    {"ok": False, "error": "session has an active worker"}, status_code=409
                )
            try:
                connection = qwen_connection(request)
                selected_model = normalize_session_model(body.get("model"), connection)
                if state.get("_session_model") != selected_model:
                    await asyncio.to_thread(
                        model_provider.probe_model_connection, selected_model,
                        request_capture=request_capture(state, "model_readiness", include_turn=False),
                        supplied=connection if selected_model.startswith("qwencloud/") else None,
                    )
                model = change_session_model(state, selected_model, connection)
            except ValueError as exc:
                _log.warning("session model change rejected sid=%s: %s", session_id, exc)
                return JSONResponse(
                    {"ok": False, "error": "Invalid model selection or session state"},
                    status_code=409,
                )
            except (model_provider.APIError, model_provider.ModelConfigurationError) as exc:
                _log.warning("session model readiness failed sid=%s: %s", session_id, exc)
                await asyncio.to_thread(
                    _save_session, working_dir=ctx.working_dir, session_id=session_id, state=state,
                )
                return JSONResponse({"ok": False, "error": "Model readiness check failed"}, status_code=503)
            await asyncio.to_thread(
                _save_session, working_dir=ctx.working_dir, session_id=session_id, state=state
            )
        return JSONResponse({"ok": True, "session_id": session_id, "model": model})

    @app.post("/api/sessions/{session_id}/objective/retry")
    async def api_sessions_retry_interpretation(session_id: str, request: Request) -> JSONResponse:
        user_id = resolve_user(ctx, request)
        owner = await asyncio.to_thread(load_session_state_for_owner_check, ctx, session_id)
        if owner is None:
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        if not session_matches_request(owner, user_id=user_id, workspace_dir=None):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        if not isinstance(body, dict) or set(body) != {"turn_uid", "user_text"}:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        lock = ctx.locks.setdefault(session_id, asyncio.Lock())
        if lock.locked():
            return JSONResponse(
                {"ok": False, "error": "session has an active turn"}, status_code=409,
            )
        async with lock:
            from tars.agentic.objective.conversation_transition import SemanticClassificationError
            from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
            from tars.server.objective_recovery import retry_original_interpretation

            try:
                state = await asyncio.to_thread(_hydrate_retry_session, ctx, session_id, user_id)
                if state.get("_recovery_resume_active") or state.get("_running_turn_id"):
                    return JSONResponse(
                        {"ok": False, "error": "session has an active worker"}, status_code=409,
                    )
                tree = await asyncio.to_thread(
                    retry_original_interpretation, state, body["turn_uid"], body["user_text"],
                )
            except (ObjectiveRuntimeError, SemanticClassificationError) as exc:
                _log.warning("objective interpretation retry failed sid=%s: %s", session_id, exc)
                return JSONResponse({"ok": False, "error": "Objective retry failed"}, status_code=409)
            return await asyncio.to_thread(
                _persist_retry_result, ctx, session_id, state, tree.revision,
            )

    @app.post("/api/sessions/{session_id}/fork")
    async def api_sessions_fork(session_id: str, request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        user_id = resolve_user(ctx, request)
        try:
            requested_workspace = validate_request_workspace(body.get("workspace_dir"))
        except WorkspaceRequestError as exc:
            return JSONResponse({"ok": False, "error": exc.detail}, status_code=400)
        source = await asyncio.to_thread(load_session_state_for_owner_check, ctx, session_id)
        if source is None:
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        if not session_matches_request(
            source, user_id=user_id, workspace_dir=requested_workspace
        ):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        source_snapshot = await _fork_source_snapshot(
            ctx, session_id=session_id, source=source
        )
        from tars.agentic.model.session_model import session_model_for_state

        if not session_model_for_state(source_snapshot):
            return JSONResponse(
                {"ok": False, "error": "source session has no selected model"}, status_code=409
            )
        fork_id, fork_state, _ = await asyncio.to_thread(
            get_or_create_state, ctx,
            sid=None,
            user_id=user_id,
            workspace_dir=source_snapshot.get("working_dir") or None,
        )
        copied = source_snapshot
        for key in (
            "_session_checkpoint", "_session_journal", "_turn_in_flight", "_running_turn_id",
            "_tool_calls_pending", "_remote_tool_leases", "_tool_result_inbox",
            "_tool_outbox_turn_id", "_tool_outbox_dispatched_at", "_pending_user_text",
            "_turn_token", "_turn_working_dir", "_turn_repository_id", "_response_chaining",
            "_response_chaining_disabled", "_session_inbox",
        ):
            copied.pop(key, None)
        now = _now_utc()
        copied.update(
            session_id=fork_id,
            user_id=user_id,
            title=(
                f"{str(source_snapshot.get('title') or 'Untitled').strip() or 'Untitled'} (fork)"
            ),
            title_generated=True,
            created_at=now,
            updated_at=now,
            session_active=False,
        )
        fork_state.clear()
        fork_state.update(copied)
        attach_session_checkpoint(ctx, fork_id, fork_state)
        apply_repository_context(fork_state, fork_state.get("working_dir") or ctx.working_dir)
        await asyncio.to_thread(
            _save_session, working_dir=ctx.working_dir, session_id=fork_id, state=fork_state,
        )
        invalidate_session_list_cache()
        session_list_channel.publish(fork_id)
        response = JSONResponse({"ok": True, "session_id": fork_id})
        response.set_cookie("tars_session", fork_id, httponly=True, samesite="lax")
        return response

    @app.post("/api/sessions/select")
    async def api_sessions_select(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid body"}, status_code=400)
        try:
            requested_workspace = validate_request_workspace(body.get("workspace_dir"))
        except WorkspaceRequestError as exc:
            return JSONResponse({"ok": False, "error": exc.detail}, status_code=400)
        sid = coerce_selected_session_id(body)
        if not sid:
            return JSONResponse({"ok": False, "error": "Missing id"}, status_code=400)
        path = _session_path(working_dir=ctx.working_dir, session_id=sid)
        if not path.exists() and sid not in ctx.sessions:
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        user_id = resolve_user(ctx, request)
        candidate = await asyncio.to_thread(load_session_state_for_owner_check, ctx, sid)
        if candidate is None:
            return JSONResponse({"ok": False, "error": "Unknown session id"}, status_code=404)
        if not session_matches_request(
            candidate, user_id=user_id, workspace_dir=requested_workspace
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Session does not belong to this user/workspace",
                    "owner_mismatch": session_owner(candidate) != user_id,
                },
                status_code=403,
            )
        selected_sid, selected_state, _ = await _hydrate_selected_session(
            ctx, sid=sid, user_id=user_id, workspace_dir=requested_workspace
        )
        lock = ctx.locks.get(selected_sid)
        sessions = session_list_with_selected(
            await asyncio.to_thread(list_sessions_for_user, ctx, user_id),
            selected_sid=selected_sid,
            selected_state=selected_state,
        )
        history_sync = build_history_sync(
            selected_state.get("history") or [], state=selected_state,
            known_length=body.get("known_history_length"),
            known_fingerprint=body.get("known_history_fingerprint"),
        )
        response = JSONResponse(
            {
                "ok": True,
                "session_id": selected_sid,
                "user_id": user_id,
                "sessions": sessions,
                "repositories": repositories_payload(ctx, user_id),
                **history_sync,
                "turns": session_turns_view(selected_state.get("turns")),
                "accepted_queued_message_ids": accepted_queued_message_ids(selected_state),
                "accepted_queue_origin_ids": accepted_queue_origin_ids(selected_state),
                "live_stream": _live_stream_snapshot(selected_state),
                "working_dir": selected_state.get("working_dir") or "",
                "repository_id": selected_state.get("repository_id") or "",
                "turn_evidence_rounds": selected_state.get("_turn_evidence_rounds") or [],
                "context_inspector": context_inspector_payload(selected_state),
                "skills": skills_payload(selected_state),
                "active_model": active_model_payload(selected_state),
                "session_model": str(selected_state.get("_session_model") or ""),
                "usage": usage_payload(selected_state),
                "main_objective": str(selected_state.get("main_objective") or ""),
                **compatibility_snapshot(selected_state),
                "turn_active": bool(lock and lock.locked()),
                "session_draining": session_is_draining(selected_state, lock),
            }
        )
        response.set_cookie("tars_session", selected_sid, httponly=True, samesite="lax")
        return response

    @app.get("/api/sessions/stream")
    async def api_sessions_stream(request: Request):
        user_id = resolve_user(ctx, request)

        async def sessions_generator():
            subscriber = session_list_channel.subscribe()
            try:
                def listing_snapshot():
                    return (
                        list_sessions_for_user(ctx, user_id),
                        repositories_payload(ctx, user_id),
                    )

                # Catch-up snapshot: a title that landed while this client was
                # disconnected or reconnecting has no pending notice to replay,
                # so the sidebar would otherwise stay "Untitled" indefinitely.
                sessions, repositories = await asyncio.to_thread(listing_snapshot)
                yield {
                    "event": "sessionsUpdate",
                    "data": json.dumps({
                        "session_id": "", "sessions": sessions,
                        "repositories": repositories,
                    }),
                }
                while True:
                    if not await subscriber.wait(timeout=15):
                        yield {"event": "ping", "data": ""}
                        continue
                    changed_session_id = subscriber.last_session_id
                    sessions, repositories = await asyncio.to_thread(listing_snapshot)
                    yield {
                        "event": "sessionsUpdate",
                        "data": json.dumps(
                            {
                                "session_id": changed_session_id, "sessions": sessions,
                                "repositories": repositories,
                            }
                        ),
                    }
            finally:
                session_list_channel.unsubscribe(subscriber)

        return EventSourceResponse(sessions_generator(), ping=15)

    @app.get("/api/sessions/active")
    def api_sessions_active(request: Request) -> JSONResponse:
        user_id = resolve_user(ctx, request)
        active: list[str] = []
        for sid, lock in list(ctx.locks.items()):
            if not lock.locked():
                continue
            state = ctx.sessions.get(sid)
            if state is None or session_owner(state) != user_id:
                continue
            active.append(sid)
        return JSONResponse({"active": active})
