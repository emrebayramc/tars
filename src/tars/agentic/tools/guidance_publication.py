"""Publish workspace policy only from acknowledged mutations and complete source reads."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from tars.agentic.workspace.checkout_executor import uses_remote_checkout
from tars.agentic.workspace.mutation_receipts import FILE_MUTATION_SUCCESS_PREFIXES
from tars.agentic.workspace.workspace_read_receipt import complete_workspace_read
from tars.project.cursor_rules import format_root_docs_block
from tars.project.guidance_snapshot import GUIDANCE_PATHS
from tars.runtime_context import turn_scratch

_SUCCESS_PREFIXES = {
    **FILE_MUTATION_SUCCESS_PREFIXES,
    "SaveRule": ("Rule '",),
}


def _guidance_path(path, cwd, state):
    from tars.agentic.workspace.file_safety import _resolve_path

    if not isinstance(path, str) or not path:
        return None
    root = Path(state.get("working_dir") or cwd).resolve()
    resolved = Path(_resolve_path(path, cwd)).resolve()
    if not resolved.is_relative_to(root):
        return None
    relative = resolved.relative_to(root).as_posix()
    return relative if relative in GUIDANCE_PATHS else None


def stage_rule_write(state, call_id, content):
    turn_scratch(state).setdefault("_pending_guidance_writes", {})[call_id] = content


def has_guidance_mutation(batch, cwd, state):
    for _, name, args in batch:
        if name == "SaveRule":
            return True
        if state is None or name not in _SUCCESS_PREFIXES:
            continue
        paths = (
            [file.get("path") for file in args.get("files") or []]
            if name == "MultiFileBulkStrReplace" else [args.get("path") or args.get("file_path")]
        )
        if any(_guidance_path(path, str(args.get("_execution_cwd") or cwd), state) for path in paths):
            return True
    return False


def _read_remote_guidance(state, cwd, path):
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch

    call_id = "guidance-read-" + uuid4().hex
    results = execute_tool_batch(
        [(call_id, "Read", {"path": path, "start_line": 1})],
        cwd, None, state, state.get("_turn_token"),
    )
    result = next((item for item in results if item["tool_call_id"] == call_id), None)
    content, error = complete_workspace_read(state, cwd, path, call_id, result)
    scratch = turn_scratch(state)
    (scratch.get("_full_output_artifact_chars") or {}).pop(call_id, None)
    (scratch.get("_full_output_artifact_sha256") or {}).pop(call_id, None)
    return content, error


def _publish(state, updates, unavailable):
    if not updates and not unavailable:
        return
    if uses_remote_checkout(state) or "_workspace_files" in state:
        files = dict(state.get("_workspace_files") or {})
        for path, content in updates.items():
            if content is None:
                files.pop(path, None)
            else:
                files[path] = content
        state["_workspace_files"] = files
    if "AGENTS.md" in updates:
        body = (updates["AGENTS.md"] or "").strip()
        state["_root_agent_docs"] = format_root_docs_block([("AGENTS.md", body)]) if body else ""
    unknown = dict(state.get("_workspace_guidance_unavailable") or {})
    unknown.update(unavailable)
    for path in updates:
        unknown.pop(path, None)
    state["_workspace_guidance_unavailable"] = unknown
    state["_workspace_guidance_version"] = int(state.get("_workspace_guidance_version") or 0) + 1


def publish_guidance_results(state, batch, results, cwd):
    if state is None:
        return
    by_id = {result["tool_call_id"]: result for result in results}
    pending = turn_scratch(state).setdefault("_pending_guidance_writes", {})
    updates, unavailable = {}, {}
    for call_id, name, args in batch:
        staged_rule = pending.pop(call_id, None)
        result = by_id.get(call_id)
        operation_cwd = str(args.get("_execution_cwd") or cwd)
        if name == "Read" and args.get("start_line") in (None, 1) and args.get("end_line") is None:
            relative = _guidance_path(args.get("path"), operation_cwd, state)
            if relative is not None:
                content, error = complete_workspace_read(state, operation_cwd, relative, call_id, result)
                if error is None:
                    updates[relative] = content
            continue
        if (
            name not in _SUCCESS_PREFIXES or result is None or result.get("objective_stale")
        ):
            continue
        uncertain = result.get("mutation_acknowledged") is False
        if not uncertain and not str(result.get("content") or "").startswith(_SUCCESS_PREFIXES[name]):
            continue
        paths = (
            [".tars/rules.md"] if name == "SaveRule" else
            [file.get("path") for file in args.get("files") or []]
            if name == "MultiFileBulkStrReplace" else [args.get("path") or args.get("file_path")]
        )
        for path in paths:
            relative = _guidance_path(path, operation_cwd, state)
            if relative is None:
                continue
            if uncertain:
                unavailable[relative] = (
                    f"{relative}: the mutation was not acknowledged; its filesystem outcome "
                    "is unconfirmed. Retrieve the complete current source before relying on it."
                )
            elif name == "Delete":
                updates[relative] = None
            elif name == "Write":
                updates[relative] = args["content"]
            elif not uses_remote_checkout(state):
                if name == "SaveRule":
                    from tars.agentic.workspace.tool_file_mutations import _invalidate_read_cache

                    _invalidate_read_cache(
                        str((Path(state.get("working_dir") or cwd) / relative).resolve()),
                        state, revision_changed=True,
                    )
                updates[relative] = (Path(state.get("working_dir") or cwd) / relative).read_text(
                    encoding="utf-8",
                )
            elif name == "SaveRule":
                if staged_rule is None:
                    raise RuntimeError("Acknowledged SaveRule has no staged policy content.")
                updates[relative] = staged_rule
            else:
                content, error = _read_remote_guidance(
                    state, str(state.get("working_dir") or cwd), relative,
                )
                if error is None:
                    updates[relative] = content
                else:
                    unavailable[relative] = error
    _publish(state, updates, unavailable)
