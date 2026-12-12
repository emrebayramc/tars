"""general-purpose sub-agent: full tool access for research + edits.

Use case: the main agent wants to delegate a complete sub-task that may need
ANY tool — read, write, bash, grep, glob, file_outline, lint_check, etc. —
without polluting the main context. Returns a final summary.

Distinct from the other sub-agents:
- `explore`  : read-only, codebase Q&A.
- `shell`    : focused on bash + read/edit, smaller iteration cap.
- `general`  : full toolset (everything `shell` has + lint_check + fetch_url +
              web_search), longer iteration cap. Closest to a "mini me".

Loop body shared with `shell` via `runner.run_loop`.
"""

from __future__ import annotations

import os
import threading
from typing import Any

from tars.agentic.model.model_catalog import default_model
from tars.agentic.subagents.runner import run_loop
from tars.agentic.subagents.shell import _shell_tools

_GENERAL_MAX_ITERATIONS = 64
_GENERAL_TOTAL_TIMEOUT = 1200
_GENERAL_PER_LLM_TIMEOUT = 75

_GENERAL_SYSTEM = (
    "You are a general-purpose sub-agent. The main agent delegated a complete sub-task to you.\n"
    "Tools: Shell, Read, ReadSkill, Grep, Glob, FileOutline, Write, MultiFileBulkStrReplace, "
    "ReadLints, WebFetch, WebSearch.\n"
    "\n"
    "RULES:\n"
    "- Advance the assigned outcome from retained source evidence; do not restart setup.\n"
    "- Batch independent tool calls in one response.\n"
    "- Validate only as allowed by the user's instructions and project policy; report unknowns.\n"
    "- Stay narrowly on the delegated prompt; do not expand scope.\n"
    "- Final response: a precise summary the main agent can act on (what changed, "
    "files touched, follow-up the user should know about).\n"
    "- NEVER run destructive commands (`rm -rf /`, `git push --force` to main, etc.).\n"
)


# See the comment in `subagents/shell.py::_shell_tools` for why these names
# MUST stay PascalCase (matching `execute_tool` + `toolExecutor.ts` schemas).
def _extra_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": "ReadLints",
            "description": "Run lint on the given files (ruff for .py, eslint for .js/.ts).",
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["paths"],
            },
        },
        {
            "type": "function",
            "name": "WebFetch",
            "description": "Fetch a URL and return readable text.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
        {
            "type": "function",
            "name": "WebSearch",
            "description": "Web search; returns top result summaries.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    ]


def _general_tools() -> list[dict[str, Any]]:
    return _shell_tools() + _extra_tools()


def _general_model() -> str:
    return (
        os.environ.get("TARS_GENERAL_SUBAGENT_MODEL")
        or os.environ.get("TARS_ORCHESTRATOR_MODEL")
        or default_model()
    )


def run_general_subagent(
    prompt: str, cwd: str, state: dict[str, Any] | None = None, model: str | None = None,
    cancellation_event: threading.Event | None = None,
    delegation: dict[str, Any] | None = None,
    task_id: str | None = None, turn_id: int | None = None,
    turn_scope: tuple[object, object] | None = None,
) -> str:
    return run_loop(
        prompt=prompt,
        cwd=cwd,
        model=model or _general_model(),
        system=_GENERAL_SYSTEM,
        tools=_general_tools(),
        max_iterations=_GENERAL_MAX_ITERATIONS,
        total_timeout=_GENERAL_TOTAL_TIMEOUT,
        per_llm_timeout=_GENERAL_PER_LLM_TIMEOUT,
        label="general",
        state=state,
        cancellation_event=cancellation_event,
        delegation=delegation,
        task_id=task_id,
        turn_id=turn_id,
        turn_scope=turn_scope,
    )
