from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.auth import LOCAL_USER_ID
from tars.server.chat_state import _validated_session_id
from tars.server.repository_context import (
    canonical_repository_path,
    record_repository_remote,
    register_executor_context,
    repository_id_for_path,
)
from tars.server.repository_groups import build_repository_groups, repository_entry
from tars.server.server_context import ServerContext, request_user_id
from tars.server.session_deletion import delete_session_data
from tars.server.session_listing import invalidate_session_list_cache, search_sessions
from tars.server.session_route_helpers import (
    list_sessions_for_user,
    load_session_state_for_owner_check,
)
from tars.server.session_store import session_matches_request
from tars.server.session_store_helpers import sessions_dir


def _user_id(ctx: ServerContext, request: Request) -> str:
    return request_user_id(
        request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
    )


def repositories_payload(ctx: ServerContext, user_id: str) -> list[dict[str, Any]]:
    preferences = ctx.repository_preferences.get_for_user(user_id)
    return build_repository_groups(
        list_sessions_for_user(ctx, user_id, per_repository_limit=0), preferences
    )


def repository_sessions_payload(
    ctx: ServerContext, *, user_id: str, repository_id: str, offset: int, limit: int
) -> dict[str, Any]:
    sessions = [
        session
        for session in list_sessions_for_user(ctx, user_id, per_repository_limit=0)
        if str(session.get("repository_id") or "") == repository_id
    ]
    page = sessions[offset : offset + limit]
    return {
        "sessions": page,
        "has_more": offset + len(page) < len(sessions),
    }


def _body_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def register_repository_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/execution-policy")
    async def api_execution_policy(request: Request) -> JSONResponse:
        from tars.execution_policy import freeze_startup_policy

        policy = getattr(ctx, "execution_policy", None)
        if policy is None:
            policy = freeze_startup_policy()
        return JSONResponse({**policy.metadata(), "owner_id": _user_id(ctx, request)})

    @app.get("/api/sessions/{session_id}/state")
    def api_executor_session_state(session_id: str, request: Request) -> JSONResponse:
        if _validated_session_id(session_id) != session_id:
            return JSONResponse({"error": "invalid session id"}, status_code=400)
        state = load_session_state_for_owner_check(ctx, session_id)
        if state is None:
            return JSONResponse({"error": "session not found"}, status_code=404)
        if not session_matches_request(state, user_id=_user_id(ctx, request)):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        repository_id = str(state.get("repository_id") or "")
        if not repository_id:
            repository_path = canonical_repository_path(str(state.get("working_dir") or ""))
            repository_id = repository_id_for_path(repository_path) if repository_path else ""
        return JSONResponse({
            "session_id": session_id,
            "repository_id": repository_id,
        })

    @app.post("/api/repositories/executor-context")
    async def api_executor_context(request: Request) -> JSONResponse:
        body = _body_dict(await request.json())
        if body is None:
            return JSONResponse({"error": "Invalid body"}, status_code=400)
        session_id = str(body.get("session_id") or "")
        state = ctx.sessions.get(session_id)
        if state is None:
            return JSONResponse({"error": "session not found"}, status_code=404)
        owner_id = _user_id(ctx, request)
        if not session_matches_request(state, user_id=owner_id):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        try:
            context = await asyncio.to_thread(
                register_executor_context,
                ctx, state, owner_id=owner_id, session_id=session_id,
                visible_session_id=str(body.get("visible_session_id") or session_id),
                executor_id=str(body.get("executor_id") or ""),
                repository_id=str(body.get("repository_id") or ""),
                local_root=body.get("local_root"), local_cwd=body.get("local_cwd"),
                policy_revision=str(body.get("policy_revision") or ""),
                capability=str(body.get("capability") or ""),
            )
        except (ValueError, TypeError):
            return JSONResponse({"error": "executor context rejected"}, status_code=409)
        return JSONResponse({"ok": True, "context": context})

    @app.get("/api/repositories")
    def api_repositories(request: Request) -> JSONResponse:
        user_id = _user_id(ctx, request)
        return JSONResponse({"repositories": repositories_payload(ctx, user_id)})

    @app.get("/api/repositories/{repository_id:path}/sessions")
    def api_repository_sessions(repository_id: str, request: Request) -> JSONResponse:
        try:
            offset = max(0, int(request.query_params.get("offset") or "0"))
            limit = min(50, max(1, int(request.query_params.get("limit") or "7")))
        except ValueError:
            return JSONResponse({"error": "offset and limit must be integers"}, status_code=400)
        return JSONResponse(
            repository_sessions_payload(
                ctx,
                user_id=_user_id(ctx, request),
                repository_id=repository_id,
                offset=offset,
                limit=limit,
            )
        )

    @app.post("/api/sessions/search")
    async def api_search_sessions(request: Request) -> JSONResponse:
        # The query is in the body because request addresses are logged.
        body = _body_dict(await request.json())
        query = body.get("query") if body is not None else None
        if not isinstance(query, str):
            return JSONResponse({"error": "query must be text"}, status_code=400)
        sessions = await asyncio.to_thread(
            search_sessions, working_dir=ctx.working_dir, user_id=_user_id(ctx, request), query=query
        )
        return JSONResponse({"sessions": sessions})

    @app.post("/api/repositories/identities")
    async def api_repository_identities(request: Request) -> JSONResponse:
        body = _body_dict(await request.json())
        if body is None:
            return JSONResponse({"error": "Invalid body"}, status_code=400)
        reported = body.get("repositories")
        if not isinstance(reported, list):
            return JSONResponse({"error": "repositories must be a list"}, status_code=400)
        learned = 0
        for item in reported:
            if not isinstance(item, dict):
                continue
            if await asyncio.to_thread(
                record_repository_remote, item.get("path"), item.get("remote")
            ):
                learned += 1
        if learned:
            invalidate_session_list_cache()
        user_id = _user_id(ctx, request)
        return JSONResponse(
            {
                "ok": True,
                "learned": learned,
                "repositories": await asyncio.to_thread(repositories_payload, ctx, user_id),
            }
        )

    @app.post("/api/repositories")
    async def api_repositories_pin(request: Request) -> JSONResponse:
        body = _body_dict(await request.json())
        if body is None:
            return JSONResponse({"error": "Invalid body"}, status_code=400)
        path = body.get("path")
        if not isinstance(path, str) or not path.strip():
            return JSONResponse({"error": "path is required"}, status_code=400)
        await asyncio.to_thread(record_repository_remote, path, body.get("remote"))
        entry = await asyncio.to_thread(repository_entry, path)
        if entry is None:
            return JSONResponse({"error": "path is not a usable directory"}, status_code=400)
        user_id = _user_id(ctx, request)
        await asyncio.to_thread(
            ctx.repository_preferences.pin,
            user_id=user_id,
            repository_id=entry["id"],
            name=entry["name"],
            path=entry["path"],
        )
        return JSONResponse(
            {
                "ok": True,
                "repository": entry,
                "repositories": await asyncio.to_thread(repositories_payload, ctx, user_id),
            }
        )

    @app.delete("/api/repositories/{repository_id:path}")
    def api_repositories_delete(repository_id: str, request: Request) -> JSONResponse:
        user_id = _user_id(ctx, request)
        if not any(group["id"] == repository_id for group in repositories_payload(ctx, user_id)):
            return JSONResponse({"error": "repository not found"}, status_code=404)
        session_ids = {
            path.stem for path in sessions_dir(working_dir=ctx.working_dir).glob("*.json")
        }
        session_ids.update(ctx.sessions)
        owned = []
        for session_id in session_ids:
            state = load_session_state_for_owner_check(ctx, session_id)
            if not isinstance(state, dict) or not session_matches_request(state, user_id=user_id):
                continue
            working_dir = str(state.get("working_dir") or "")
            canonical = canonical_repository_path(working_dir)
            if str(state.get("repository_id") or "") == repository_id or (
                canonical and repository_id_for_path(canonical) == repository_id
            ):
                owned.append((session_id, state))
        for session_id, state in owned:
            delete_session_data(ctx, session_id, state)
        ctx.repository_preferences.forget(user_id=user_id, repository_id=repository_id)
        return JSONResponse(
            {
                "ok": True,
                "session_ids": [sid for sid, _ in owned],
                "repositories": repositories_payload(ctx, user_id),
            }
        )

    @app.post("/api/repositories/{repository_id:path}/hidden")
    async def api_repositories_hide(repository_id: str, request: Request) -> JSONResponse:
        body = _body_dict(await request.json()) or {}
        hidden = bool(body.get("hidden", True))
        user_id = _user_id(ctx, request)
        if hidden:
            await asyncio.to_thread(
                ctx.repository_preferences.unpin,
                user_id=user_id,
                repository_id=repository_id,
            )
        await asyncio.to_thread(
            ctx.repository_preferences.set_hidden,
            user_id=user_id, repository_id=repository_id, hidden=hidden
        )
        return JSONResponse(
            {
                "ok": True,
                "hidden": hidden,
                "repositories": await asyncio.to_thread(repositories_payload, ctx, user_id),
            }
        )
