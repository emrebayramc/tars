"""Instruction assembly lifecycle for the agent turn loop."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tars.agentic.context.instructions import (
    InstructionSegments,
    _build_instruction_segments,
    workspace_guidance_segments,
)
from tars.agentic.objective.objective_projection import committed_objective_projection
from tars.agentic.usage.execution_budget import note_execution_budget_iteration
from tars.runtime_context import turn_scratch


def build_turn_instructions(
    state: dict[str, Any], user_text: str
) -> tuple[str, InstructionSegments]:
    """Build the exact instruction payload and its telemetry segments."""
    segments = _build_instruction_segments(state, user_text)
    turn_scratch(state)["_rendered_guidance_version"] = int(
        state.get("_workspace_guidance_version") or 0
    )
    return segments.render(), segments


def build_iteration_instructions(
    state: dict[str, Any], segments: InstructionSegments
) -> tuple[str, InstructionSegments]:
    """Refresh committed tree and iteration telemetry without rebuilding stable guidance."""
    from tars.agentic.primary.primary_turn_scope import format_primary_scope, primary_scope_for_state
    from tars.agentic.tools.tool_availability import tool_availability_context

    projection = committed_objective_projection(state)
    guidance_version = int(state.get("_workspace_guidance_version") or 0)
    if turn_scratch(state).get("_rendered_guidance_version", 0) != guidance_version:
        segments = replace(segments, workspace_guidance=workspace_guidance_segments(state))
        turn_scratch(state)["_rendered_guidance_version"] = guidance_version
    turn_scratch(state)["_iteration_objective_projection"] = projection
    segments = replace(
        segments,
        primary_scope=(format_primary_scope(state),) if primary_scope_for_state(state) else (),
    )
    expired_paths = state.pop("_failed_path_guidance_expired", False)
    dirty_paths = state.pop("_failed_path_guidance_dirty", False)
    if expired_paths:
        from tars.agentic.workspace.failed_path_memory import unverified_project_context

        project = unverified_project_context(state, state.get("_project_context") or "")
        block = f"\n<project_map>\n{project}\n</project_map>" if project else ""
        segments = replace(segments, project_map=(block,) if block else ())
    elif dirty_paths:
        from tars.agentic.workspace.failed_path_memory import corrected_project_context

        project = corrected_project_context(state, state.get("_project_context") or "")
        block = f"\n<project_map>\n{project}\n</project_map>" if project else ""
        segments = replace(segments, project_map=(block,) if block else ())
    note_execution_budget_iteration(state)
    turn_scratch(state)["_iteration_feedback"] = tool_availability_context(state)
    return segments.render(), segments
