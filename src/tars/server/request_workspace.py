"""Validate selected request workspaces without changing historical path handling."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from tars.server.repository_context import resolved_workspace_path


class WorkspaceRequestError(HTTPException):
    def __init__(
        self,
        detail: str = "Invalid workspace_dir: supply an allowed workspace path or leave it blank.",
    ) -> None:
        super().__init__(status_code=400, detail=detail)


def validate_request_workspace(value: Any) -> str | None:
    """Keep omitted/blank defaults, but never turn a rejected selection into one."""
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value:
        raise WorkspaceRequestError()
    if not value.strip():
        return None
    try:
        value.encode("utf-8")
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
    selected: str | None = None
    # Compare execution paths, not repository roots: distinct subdirectories conflict.
    for key in ("workspace_dir", "workspaceDir"):
        values = params.getlist(key) if hasattr(params, "getlist") else [params.get(key)]
        for value in values:
            resolved = validate_request_workspace(value)
            if resolved is None:
                continue
            if selected is not None and resolved != selected:
                raise WorkspaceRequestError("Conflicting workspace selections: supply one workspace path.")
            selected = resolved
    return selected


async def workspace_error_response(request: Request, exc: WorkspaceRequestError) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
