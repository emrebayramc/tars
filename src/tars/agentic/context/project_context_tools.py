"""On-demand project evidence and source-attributed note updates."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tars.project.context import ProjectContext
from tars.project.context_notes import note_catalog, note_evidence
from tars.project.context_snapshot import (
    CONTEXT_PATH,
    SNAPSHOT_KEY,
    ProjectContextError,
    parse_context_document,
    store_context_snapshot,
    workspace_context_snapshot,
)


def load_project_context(cwd: str, state: dict[str, Any] | None) -> ProjectContext:
    state = state or {}
    remote = state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None
    if not remote and Path(cwd).is_dir():
        return ProjectContext.load(cwd)
    files = state.get("_workspace_files") or {}
    snapshot = workspace_context_snapshot(files)
    cached = state.get("_remote_project_map_json")
    ctx = ProjectContext.from_mapping(
        parse_context_document(cached) if cached else {},
        fallback_name=Path(cwd).name, fallback_path=cwd,
    )
    if snapshot is not None:
        return ctx.with_workspace_snapshot(snapshot)
    return ctx


def read_project_context(
    args: dict[str, Any], cwd: str, state: dict[str, Any] | None,
) -> str:
    try:
        ctx = load_project_context(cwd, state)
    except ProjectContextError as exc:
        return f"ERROR: {exc}"
    note_id = args.get("id")
    if note_id is None:
        return json.dumps({"authority": "reference_only", "notes": note_catalog(ctx.context_notes)})
    note = next((
        note for note in ctx.context_notes
        if isinstance(note, dict) and note.get("id") == note_id
    ), None)
    if note is None:
        return f"ERROR: Project context note {note_id!r} is not present."
    return json.dumps(note_evidence(note), ensure_ascii=True)


def update_project_note(
    ctx: ProjectContext, args: dict[str, Any], state: dict[str, Any] | None,
    call_id: str | None,
) -> str:
    operation = args.get("operation")
    note_id = args.get("id")
    if not isinstance(note_id, str) or not note_id.strip():
        raise ProjectContextError("Project notes require a nonempty id")
    note_id = note_id.strip()
    state = state or {}
    source = {
        "kind": "assistant_tool",
        "session_id": state.get("session_id") or state.get("id"),
        "turn_uid": state.get("_current_turn_uid"),
        "call_id": call_id,
    }
    if operation == "delete":
        removed = ctx.remove_note(note_id)
        return f"Project context note {note_id!r} {'deleted' if removed else 'was not present'}."
    if operation == "deprecate":
        found = ctx.deprecate_note(note_id, reason=args.get("text") or "", source=source)
        status = "marked legacy" if found else "was not present"
        return f"Project context note {note_id!r} {status}."
    if operation != "upsert":
        raise ProjectContextError(
            "SaveProjectContext operation must be upsert, deprecate, or delete"
        )
    previous = next((
        note for note in ctx.context_notes
        if isinstance(note, dict) and note.get("id") == note_id
    ), {})
    kind = args.get("kind", previous.get("kind", "unknown"))
    scope = args.get("scope", previous.get("scope", ""))
    if (
        args.get("kind") not in {"observation", "proposal"}
        or not isinstance(args.get("scope"), str) or not args["scope"].strip()
    ):
        raise ProjectContextError(
            "Project note upserts require kind (observation/proposal) and scope"
        )
    if not isinstance(args.get("text"), str) or not args["text"].strip():
        raise ProjectContextError("Project note upserts require nonempty text")
    ctx.upsert_note(
        note_id,
        args["text"],
        paths=args.get("paths", previous.get("paths", [])),
        status="active",
        supersedes=args.get("supersedes"), kind=kind, scope=scope, source=source,
    )
    return f"Project context note {note_id!r} saved."


def project_context_write_state(state: dict[str, Any]) -> dict[str, Any]:
    """Stage batched writes without publishing unacknowledged notes to the live turn."""
    return {**state, "_workspace_files": dict(state.get("_workspace_files") or {})}


def observe_remote_project_context(
    state: dict[str, Any], name: str, args: dict[str, Any], receipt: dict[str, Any], cwd: str,
) -> None:
    """Publish actual source observations; uncertain writes cannot seed a later merge."""
    from tars.agentic.workspace.file_safety import _resolve_path
    from tars.agentic.workspace.workspace_read_receipt import complete_workspace_read

    if receipt.get("objective_stale"):
        return
    root = Path(state.get("working_dir") or cwd).resolve()
    paths = (
        [item.get("path") or item.get("file_path") for item in args.get("files") or []]
        if name == "MultiFileBulkStrReplace" else [args.get("path") or args.get("file_path")]
    )
    if not any(
        isinstance(path, str) and Path(_resolve_path(path, cwd)).resolve() == root / CONTEXT_PATH
        for path in paths
    ):
        return
    if name == "Read":
        if args.get("start_line") not in (None, 1) or args.get("end_line") is not None:
            return
        content, error = complete_workspace_read(
            state, cwd, CONTEXT_PATH, receipt["tool_call_id"], receipt,
        )
        if error is None:
            store_context_snapshot(state, content)
        return
    if name not in {"Write", "Delete", "MultiFileBulkStrReplace"}:
        return
    if receipt.get("mutation_acknowledged") is True and name == "Write":
        store_context_snapshot(state, args["content"])
        return
    files = state.setdefault("_workspace_files", {})
    if receipt.get("mutation_acknowledged") is True and name == "Delete":
        files.pop(CONTEXT_PATH, None)
        files[SNAPSHOT_KEY] = json.dumps({"version": 1, "state": "missing"})
        return
    files[SNAPSHOT_KEY] = json.dumps({
        "version": 1, "state": "unavailable",
        "error": (
            "Project context changed; retrieve the complete .tars/context.json source."
            if receipt.get("mutation_acknowledged") is True else
            "Project context write was not acknowledged; read the complete .tars/context.json "
            "source before another merge."
        ),
    })
