"""Complete project-context snapshots and explicit source availability."""
from __future__ import annotations

import json
from typing import Any

CONTEXT_PATH = ".tars/context.json"
SNAPSHOT_KEY = "__project_context_snapshot__"


class ProjectContextError(ValueError):
    """A note input or source error that must be reported to the primary agent."""


def parse_context_document(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise ProjectContextError(f"Invalid project context JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProjectContextError("Project context must be a JSON object")
    if "context_notes" in data and not isinstance(data["context_notes"], list):
        raise ProjectContextError("Project context_notes must be a JSON array")
    return data


def workspace_context_snapshot(files: dict[str, str]) -> dict[str, Any] | None:
    if SNAPSHOT_KEY in files:
        metadata = parse_context_document(files[SNAPSHOT_KEY])
        if metadata.get("version") != 1:
            raise ProjectContextError("Unsupported project context snapshot version")
        status = metadata.get("state")
        if status == "missing":
            return {}
        if status == "unavailable":
            error = metadata.get("error", "no source receipt")
            raise ProjectContextError(
                f"Project context snapshot unavailable: {error}"
            )
        if status != "present" or CONTEXT_PATH not in files:
            raise ProjectContextError("Project context snapshot has no complete document")
    if CONTEXT_PATH not in files:
        return None
    return parse_context_document(files[CONTEXT_PATH])


def store_context_snapshot(state: dict[str, Any], content: str) -> None:
    files = state.setdefault("_workspace_files", {})
    files[CONTEXT_PATH] = content
    files[SNAPSHOT_KEY] = json.dumps({"version": 1, "state": "present"})
