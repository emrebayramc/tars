from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from tars.server.auth import LOCAL_USER_ID
from tars.server.server_context import ServerContext, request_user_id
from tars.server.session_listing import list_sessions as _list_sessions
from tars.server.session_listing import session_display_title, session_owner_identity
from tars.server.session_store import session_path as _session_path


def resolve_user(ctx: ServerContext, request: Request) -> str:
    return request_user_id(
        request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
    )


def admin_forbidden(ctx: ServerContext, request: Request) -> JSONResponse | None:
    """403 response unless the caller may change server-wide state."""
    if ctx.auth is None or ctx.auth.is_admin(resolve_user(ctx, request)):
        return None
    return JSONResponse({"ok": False, "error": "admin only"}, status_code=403)


def load_session_state_for_owner_check(
    ctx: ServerContext, session_id: str
) -> dict | None:
    """Smallest state that answers "may this user open this session?".

    The full body is never needed here, and parsing it was pure waste: the
    caller only feeds the result to `session_matches_request`, then
    `get_or_create_state` parses the same file again. Reading the listing
    sidecar keeps a cold select off the multi-megabyte path entirely.
    """
    state = ctx.sessions.get(session_id)
    if state is not None:
        return state
    path = _session_path(working_dir=ctx.working_dir, session_id=session_id)
    if not path.exists():
        return None
    identity = session_owner_identity(path)
    if identity is not None:
        return identity
    return json.loads(path.read_text(encoding="utf-8"))


def coerce_selected_session_id(body: dict[str, Any]) -> str:
    raw = body.get("id") or body.get("session_id")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return raw.strip()


def session_list_with_selected(
    sessions: list[dict[str, Any]], *, selected_sid: str, selected_state: dict[str, Any]
) -> list[dict[str, Any]]:
    if any(str(item.get("id") or "") == selected_sid for item in sessions):
        return sessions
    selected_meta = {
        "id": selected_sid,
        "title": session_display_title(selected_state),
        "updated_at": str(selected_state.get("updated_at") or ""),
        "working_dir": str(selected_state.get("working_dir") or ""),
        "repository_id": str(selected_state.get("repository_id") or ""),
    }
    return [selected_meta, *sessions]


def list_sessions_for_user(
    ctx: ServerContext, user_id: str, *, per_repository_limit: int = 7
) -> list[dict[str, Any]]:
    return _list_sessions(
        working_dir=ctx.working_dir,
        project_dir=None,
        user_id=user_id,
        per_repository_limit=per_repository_limit,
    )


def remove_export_file(path: Path) -> None:
    path.unlink(missing_ok=True)
