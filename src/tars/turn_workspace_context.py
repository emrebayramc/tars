"""Per-turn workspace context assembly."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tars.project.context import ProjectContext
from tars.project.context_snapshot import (
    ProjectContextError,
    parse_context_document,
    workspace_context_snapshot,
)
from tars.project.cursor_rules import (
    format_root_docs_block,
    load_root_agent_docs,
    load_root_agent_docs_from_files,
    project_reminders_from_files,
)
from tars.project.mapper import (
    build_project_map,
    build_project_map_from_workspace_files,
    project_map_llm_built,
)
from tars.project.user_rules import load_user_rules
from tars.skills.loader import format_skills_index, load_skills
from tars.skills.runtime_state import (
    sticky_active_skills,
    store_skills_content_map,
    update_skills_state,
)

_log = logging.getLogger("tars.turn")
_REMOTE_MAP_STALE_DAYS = 2


def _datetime_utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_remote_map_stale(built_at: str) -> bool:
    if not built_at:
        return True
    try:
        timestamp = datetime.fromisoformat(built_at)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        return (datetime.now(UTC) - timestamp).days > _REMOTE_MAP_STALE_DAYS
    except ValueError:
        return True


def _merge_remote_ctx_with_workspace_snapshot(
    remote_ctx: ProjectContext,
    workspace_files: dict[str, str],
    working_dir: str,
) -> ProjectContext:
    raw = workspace_context_snapshot(workspace_files)
    if raw is None:
        return remote_ctx
    base_ctx = remote_ctx.with_workspace_snapshot(raw)
    if project_map_llm_built(remote_ctx):
        setattr(base_ctx, "_project_map_llm_built", True)
    return base_ctx


def _prepare_project_context(
    state: dict[str, Any], working_dir: str, workspace_files: dict[str, str],
) -> ProjectContext | None:
    remote = state.get("_remote_execution_required") or state.get("_tool_result_queue") is not None
    if not remote and Path(working_dir).is_dir():
        return build_project_map(working_dir, state=state, background=True)
    # Validate source availability before optional project-map generation.
    snapshot = workspace_context_snapshot(workspace_files)
    cached_map = state.get("_remote_project_map_json")
    cached_at = state.get("_remote_project_map_built_at") or ""
    if workspace_files.get("__file_tree__") and (not cached_map or _is_remote_map_stale(cached_at)):
        ctx = build_project_map_from_workspace_files(workspace_files, working_dir, state=state)
        if ctx:
            ctx = _merge_remote_ctx_with_workspace_snapshot(ctx, workspace_files, working_dir)
            if project_map_llm_built(ctx):
                state["_remote_project_map_json"] = json.dumps(asdict(ctx))
                state["_remote_project_map_built_at"] = _datetime_utc_iso()
        return ctx
    if cached_map:
        ctx = ProjectContext.from_mapping(
            parse_context_document(cached_map),
            fallback_name=Path(working_dir).name, fallback_path=working_dir,
        )
        if snapshot is not None:
            ctx = ctx.with_workspace_snapshot(snapshot)
        state["_remote_project_map_json"] = json.dumps(asdict(ctx))
        return ctx
    if snapshot is not None:
        return ProjectContext.from_mapping(
            snapshot, fallback_name=Path(working_dir).name, fallback_path=working_dir,
        )
    return None


def prepare_turn_workspace_context(state: dict[str, Any]) -> str:
    """Populate prompt context derived from the repository bound to this turn."""
    working_dir = str(state.get("_turn_working_dir") or state.get("working_dir") or "")
    if working_dir:
        from tars.agentic.workspace.checkout_executor import uses_remote_checkout

        if not uses_remote_checkout(state):
            state.pop("_workspace_guidance_unavailable", None)
        workspace_files = state.get("_workspace_files") or {}
        local_skills = state.pop("_local_project_skills", None)
        all_skills = load_skills(
            working_dir,
            local_project_skills=local_skills if isinstance(local_skills, dict) else None,
        )
        store_skills_content_map(state, all_skills)
        active_skills = sticky_active_skills(state, all_skills)
        update_skills_state(state, all_skills=all_skills, active_skills=active_skills)
        state.pop("_active_skill_names", None)
        if all_skills:
            state["_skills_index"] = format_skills_index(all_skills)
        else:
            state.pop("_skills_index", None)

        try:
            ctx = _prepare_project_context(state, working_dir, workspace_files)
        except ProjectContextError as exc:
            state["_project_context"] = f"Project context unavailable: {exc}"
            state["_project_key_files"] = []
        else:
            state["_project_context"] = ctx.to_prompt_context() if ctx else ""
            state["_project_key_files"] = ctx.key_files if ctx else []

        if uses_remote_checkout(state):
            root_docs = load_root_agent_docs_from_files(workspace_files)
            reminders_text = project_reminders_from_files(workspace_files)
        else:
            root_docs = load_root_agent_docs(working_dir)
            reminders_path = Path(working_dir) / ".tars" / "REMINDERS.md"
            reminders_text = (
                reminders_path.read_text(encoding="utf-8").strip()
                if reminders_path.is_file()
                else ""
            )

        state.pop("_cursor_rule_index", None)
        state.pop("_cursor_always_rules", None)

        root_guidance = format_root_docs_block(root_docs)
        if root_guidance:
            state["_root_agent_docs"] = root_guidance
        else:
            state.pop("_root_agent_docs", None)
        state.pop("_root_agent_doc_index", None)

        if reminders_text:
            state["_project_reminders"] = reminders_text

    user_rules_text = load_user_rules()
    if user_rules_text:
        state["_user_rules"] = user_rules_text
    else:
        state.pop("_user_rules", None)
    return working_dir
