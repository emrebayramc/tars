from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tars.agentic.context.history_input import _format_working_memory
from tars.agentic.context.prompt_input_helpers import format_ide_context as _format_ide_context
from tars.agentic.context.workspace_guidance import binding_workspace_guidance
from tars.agentic.objective.conversation_transition import (
    format_conversation_transition_instruction,
)
from tars.agentic.objective.objective_projection import committed_objective_projection
from tars.agentic.system_prompt import CORE_TEXT
from tars.agentic.system_prompt import build_system_prompt as _build_system_prompt
from tars.agentic.usage.execution_budget import format_execution_budget_instruction
from tars.agentic.workspace.shell_tools import local_shell_context
from tars.approved_plan import approved_plan_text
from tars.project.cursor_rules import (
    format_tars_doc_index,
    load_tars_supplemental_docs,
)
from tars.runtime_context import turn_scratch


@dataclass(frozen=True)
class InstructionSegments:
    """Named instruction layers whose rendering matches the Responses payload."""

    core: tuple[str, ...] = ()
    dynamic_modules: tuple[str, ...] = ()
    workspace_guidance: tuple[str, ...] = ()
    project_context: tuple[str, ...] = ()
    volatile_context: tuple[str, ...] = ()
    approved_plan: tuple[str, ...] = ()
    project_map: tuple[str, ...] = ()
    project_reminders: tuple[str, ...] = ()
    skills_index: tuple[str, ...] = ()
    skills_context: tuple[str, ...] = ()
    primary_scope: tuple[str, ...] = ()

    def render(self) -> str:
        return "\n".join(
            self.core
            + self.dynamic_modules
            + self.workspace_guidance
            + self.project_context
            + self.approved_plan
            + self.project_map
            + self.project_reminders
            + self.skills_index
            + self.skills_context
            + self.volatile_context
            + self.primary_scope
        )

    def telemetry_segments(self) -> list[tuple[str, str]]:
        """Return exact, ordered payload chunks without duplicating delimiters."""
        chunks: list[tuple[str, str]] = []
        has_prior_part = False
        for name in (
            "core",
            "dynamic_modules",
            "workspace_guidance",
            "project_context",
            "approved_plan",
            "project_map",
            "project_reminders",
            "skills_index",
            "skills_context",
            "volatile_context",
            "primary_scope",
        ):
            parts = getattr(self, name)
            if not parts:
                continue
            payload = "\n".join(parts)
            if has_prior_part:
                payload = "\n" + payload
            chunks.append((name, payload))
            has_prior_part = True
        return chunks


def workspace_guidance_segments(state: dict[str, Any]) -> tuple[str, ...]:
    guidance = binding_workspace_guidance(state)
    wd = state.get("working_dir") or ""
    if wd:
        files = state.get("_workspace_files") or {}
        docs = load_tars_supplemental_docs(wd, files if isinstance(files, dict) else None)
        if docs:
            guidance.append(f"\n<tars_docs>\n{format_tars_doc_index(docs)}\n</tars_docs>\n")
    guidance.append(
        "\n<instruction_priority>\n"
        "Latest user message beats memory or reminders if they conflict. "
        "When the user asks you to verify current state, use the available tools "
        "instead of relying on stale context.\n"
        "</instruction_priority>\n"
    )
    return tuple(guidance)


def _build_instruction_segments(
    state: dict[str, Any], user_text: str = ""
) -> InstructionSegments:
    """Assemble named instruction layers in their existing payload order."""
    from tars.agentic.reminders import build_reminders

    wd = state.get("working_dir") or ""
    system_prompt = _build_system_prompt(state, user_text)
    core: list[str] = [CORE_TEXT]
    dynamic_modules: list[str] = []
    if system_prompt != CORE_TEXT:
        expected_prefix = CORE_TEXT + "\n"
        if not system_prompt.startswith(expected_prefix):
            raise ValueError("system prompt no longer starts with CORE_TEXT")
        dynamic_modules.append(system_prompt[len(expected_prefix) :])

    workspace_guidance = workspace_guidance_segments(state)

    plan_context: list[str] = []
    plan = approved_plan_text(state)
    if plan:
        plan_context.append(
            "\n<approved_plan>\n"
            "Approved plan markdown:\n"
            f"{plan}\n"
            "Follow the approved plan unless the latest user message changes it.\n"
            "</approved_plan>"
        )

    project = state.get("_project_context") or ""
    from tars.agentic.workspace.failed_path_memory import corrected_project_context

    project = corrected_project_context(state, project)
    project_map = (f"\n<project_map>\n{project}\n</project_map>",) if project else ()

    reminders = state.get("_project_reminders") or ""
    project_reminders = (
        (f"\nProject reminders (IMPORTANT — read and follow):\n{reminders}",)
        if reminders else ()
    )

    skills_index = state.get("_skills_index") or ""
    skills = state.get("_skills_context") or ""

    volatile_context: list[str] = []
    sid = state.get("session_id") or state.get("id") or ""
    if sid:
        volatile_context.append(f"\nCurrent session ID: {sid}")
    if wd:
        volatile_context.append(f"\nCurrent workspace: {wd}")
    shell_context = local_shell_context(state)
    if shell_context:
        volatile_context.append(f"\n{shell_context}")

    budget_block = format_execution_budget_instruction(state)
    if budget_block:
        # Live counters travel in incremental feedback, not this cached envelope.
        volatile_context.append("\n".join(
            line for line in budget_block.split("\n") if not line.startswith("Task size:")
        ))

    from tars.agentic.primary.primary_turn_scope import format_primary_scope, primary_scope_for_state

    primary_scope = (format_primary_scope(state),) if primary_scope_for_state(state) else ()
    transition_block = (
        "" if primary_scope else format_conversation_transition_instruction(state, user_text)
    )
    if transition_block:
        volatile_context.append(transition_block)

    ide_ctx = state.get("_ide_context")
    ide_parts: list[str] = []
    if isinstance(ide_ctx, dict) and ide_ctx:
        ide_parts.append(_format_ide_context(ide_ctx))
    if ide_parts:
        volatile_context.append(
            "\n<ide_state>\n" + "\n".join(ide_parts) + "\n</ide_state>"
        )

    wm_block = _format_working_memory(state)
    if wm_block:
        volatile_context.append(wm_block)

    memory = state.get("_memory_context") or ""
    if memory:
        volatile_context.append(f"\nRelevant memory:\n{memory}")

    reminder_block = build_reminders(state, state.get("history"))
    if reminder_block:
        volatile_context.append("\n" + reminder_block)

    turn_scratch(state)["_iteration_objective_projection"] = committed_objective_projection(state)
    return InstructionSegments(
        core=tuple(core),
        dynamic_modules=tuple(dynamic_modules),
        workspace_guidance=tuple(workspace_guidance),
        approved_plan=tuple(plan_context),
        project_map=project_map,
        project_reminders=project_reminders,
        skills_index=("\n" + skills_index,) if skills_index else (),
        skills_context=(f"\nSkills:\n{skills}",) if skills else (),
        volatile_context=tuple(volatile_context),
        primary_scope=primary_scope,
    )


def _build_instructions(state: dict[str, Any], user_text: str = "") -> str:
    """Assemble the instruction envelope: static-first, volatile-last."""
    return _build_instruction_segments(state, user_text).render()
