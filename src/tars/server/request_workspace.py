"""Validate selected request workspaces without changing historical path handling."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from tars.server.repository_context import resolved_workspace_path


class WorkspaceRequestError(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            status_code=400,
            detail="Invalid workspace_dir: supply an allowed workspace path or leave it blank.",
        )


def validate_request_workspace(value: Any) -> str | None:
    """Keep omitted/blank defaults, but never turn a rejected selection into one."""
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value:
        raise WorkspaceRequestError()
    if not value.strip():
        return None
    try:
        resolved = resolved_workspace_path(value)
    except (OSError, ValueError) as exc:
        raise WorkspaceRequestError() from exc
    if resolved is None:
        raise WorkspaceRequestError()
    return resolved


def query_workspace(request: Any) -> str | None:
    params = getattr(request, "query_params", None)
    if params is None:
        return None
    # Validate both aliases (and repeated values), even when another takes precedence.
    for key in ("workspace_dir", "workspaceDir"):
        values = params.getlist(key) if hasattr(params, "getlist") else [params.get(key)]
        for value in values:
            validate_request_workspace(value)
    return validate_request_workspace(params.get("workspace_dir") or params.get("workspaceDir"))


async def workspace_error_response(request: Request, exc: WorkspaceRequestError) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
