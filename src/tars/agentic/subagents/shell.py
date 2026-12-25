"""Shell sub-agent: an isolated agent loop with bash + read/edit tools.

Use case: the main agent delegates a multi-step shell task (set up a venv +
install + run tests + diagnose, or build + push docker, etc.) and gets back a
final summary. The sub-agent has its own LLM context, so the main agent's
context stays focused on the higher-level objective.

Differences vs `explore`:
- Full bash (not read-only).
- Includes write_file / multi-file bulk replacement so it can fix things mid-run.
- Smaller iteration cap (8) — shell tasks should be short.

Differences vs `general`:
- Smaller tool surface (no lint_check, fetch_url, web_search).
- Smaller iteration cap.

The loop body itself is shared with `general` via `runner.run_loop`.
"""

from __future__ import annotations

import copy
import os
import threading
from typing import Any

from tars.agentic.model.model_catalog import default_model
from tars.agentic.subagents.runner import run_loop
from tars.agentic.tools.tool_definitions import TOOL_DEFINITIONS_RESPONSES

_SHELL_MAX_ITERATIONS = 64
_SHELL_TOTAL_TIMEOUT = 600
_SHELL_PER_LLM_TIMEOUT = 60

_SHELL_SYSTEM = (
    "You are a focused shell sub-agent. The main agent delegated a multi-step shell task to you.\n"
    "Tools: Shell, Read, ReadSkill, Grep, Glob, FileOutline, Write, "
    "MultiFileBulkStrReplace, TodoWrite.\n"
    "\n"
    "RULES:\n"
    "- Advance the assigned outcome from retained source evidence; do not restart setup.\n"
    "- Stream multiple tool calls per iteration when steps are independent.\n"
    "- Use execution receipts for command outcomes; inspect logs to answer concrete unknowns.\n"
    "- Validate only as allowed by the user's instructions and project policy.\n"
    "- If you hit a hard error you cannot resolve, STOP and report it precisely.\n"
    "- Your final response must summarise: what you did, the outcome, any remaining issues.\n"
    "- Do NOT execute destructive commands (`rm -rf /`, `git push --force main`, etc.).\n"
)


# Subagent tool names MUST match the main-agent / desktop app schema (PascalCase).
# `execute_tool` in `tars.agentic.tools.tool_dispatch` dispatches by exact name and
# `toolExecutor.ts` in the desktop app switches on the same names —
# snake_case (`bash`, `read_file`, ...) used to silently fall to the app's
# `default:` branch returning `Tool "X" is not supported in remote execution
# mode` (or `raise RuntimeError("Unknown tool: X")` locally). Session
# `04940d2d-...` hit the remote variant on 2026-05-20 from a `Task` call.
def _canonical_tool(name: str) -> dict[str, Any]:
    """Use the main-agent schema so subagents cannot drift from TodoWrite."""
    return copy.deepcopy(next(tool for tool in TOOL_DEFINITIONS_RESPONSES if tool["name"] == name))


def _shell_tools() -> list[dict[str, Any]]:
    return [
        _canonical_tool("Shell"),
        {
            "type": "function",
            "name": "Read",
            "description": "Read file contents with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
        {
            "type": "function",
            "name": "ReadSkill",
            "description": "Load a skill by its exact catalog name before applying it.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
        {
            "type": "function",
            "name": "Grep",
            "description": "Search file contents with regex.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "include": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
        {
            "type": "function",
            "name": "Glob",
            "description": "Find files matching a glob pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
        {
            "type": "function",
            "name": "FileOutline",
            "description": "List functions/classes with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
        {
            "type": "function",
            "name": "Write",
            "description": "Create or overwrite a file with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
        _canonical_tool("MultiFileBulkStrReplace"),
        _canonical_tool("TodoWrite"),
    ]


def _shell_model() -> str:
    return (
        os.environ.get("TARS_SHELL_MODEL")
        or os.environ.get("TARS_ORCHESTRATOR_MODEL")
        or default_model()
    )


def run_shell_subagent(
    prompt: str, cwd: str, state: dict[str, Any] | None = None, model: str | None = None,
    cancellation_event: threading.Event | None = None,
    delegation: dict[str, Any] | None = None,
    task_id: str | None = None, turn_id: int | None = None,
    turn_scope: tuple[object, object] | None = None,
) -> str:
    return run_loop(
        prompt=prompt,
        cwd=cwd,
        model=model or _shell_model(),
        system=_SHELL_SYSTEM,
        tools=_shell_tools(),
        max_iterations=_SHELL_MAX_ITERATIONS,
        total_timeout=_SHELL_TOTAL_TIMEOUT,
        per_llm_timeout=_SHELL_PER_LLM_TIMEOUT,
        label="shell",
        state=state,
        cancellation_event=cancellation_event,
        delegation=delegation,
        task_id=task_id,
        turn_id=turn_id,
        turn_scope=turn_scope,
    )
