from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from tars import model_provider
from tars.agentic.model.cancellable_provider import run_cancellable_provider
from tars.agentic.model.llm_retry import TurnModelCancelledError
from tars.agentic.model.model_catalog import default_model
from tars.agentic.subagents.activity import publish_activity
from tars.agentic.subagents.delegated_evidence import (
    delegation_reminder,
    delegation_still_current,
    refresh_delegation,
    release_inherited_reads,
)
from tars.agentic.subagents.exploration_contract import ExplorationResult
from tars.agentic.subagents.model_continuity import provider_failure
from tars.agentic.subagents.replay_context import (
    EVIDENCE_TOOL_NAMES,
    EVIDENCE_TOOLS,
    retrieve_tool_evidence,
)
from tars.agentic.subagents.runner import _isolated_subagent_state
from tars.agentic.usage._usage import record_usage
from tars.agentic.usage.usage_call_ledger import exploration_usage_call
from tars.agentic.workspace.checkout_executor import uses_remote_checkout
from tars.execution_policy import compile_readonly
from tars.llm_request_capture import request_capture
from tars.llm_utils import is_reasoning_model
from tars.runtime_context import turn_resources
from tars.server.remote_tool_inbox import require_remote_tool_dispatch

_log = logging.getLogger("tars.agentic")


def _explore_model() -> str:
    return os.environ.get("TARS_EXPLORE_MODEL") or os.environ.get("TARS_ORCHESTRATOR_MODEL") or default_model()


_EXPLORE_TOOLS = [
    {
        "type": "function",
        "name": "FileOutline",
        "description": "List functions/classes/defs with line numbers for one file. Call before reading huge files.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "Read",
        "description": "Read file contents. Returns content with line numbers.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "start_line": {"type": "integer", "description": "Start line (1-indexed)"},
                "end_line": {"type": "integer", "description": "End line (1-indexed)"},
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "Grep",
        "description": "Search file contents using regex. Returns matching lines with paths and line numbers.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern"},
                "path": {"type": "string", "description": "File or directory (default: working dir)"},
                "include": {"type": "string", "description": "Glob filter (e.g. '*.py')"},
            },
            "required": ["pattern"],
        },
    },
    {
        "type": "function",
        "name": "Glob",
        "description": "Find files matching a glob pattern. Returns file paths.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern (e.g. '**/*.py')"},
                "path": {"type": "string", "description": "Base directory"},
            },
            "required": ["pattern"],
        },
    },
    {
        "type": "function",
        "name": "Shell",
        "description": (
            "Run a bounded read-only command (pwd, ls, head, tail, git status/log). "
            "Use Read, Grep, Glob, or FileOutline for other source inspection."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command (read-only only)"},
            },
            "required": ["command"],
        },
    },
    {
        "type": "function",
        "name": "SemanticSearch",
        "description": "Search the codebase by meaning. Returns relevant code chunks ranked by similarity.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language query"},
                "limit": {"type": "integer", "description": "Max results (default: 10)"},
            },
            "required": ["query"],
        },
    },
]

_EXPLORE_MAX_ITERATIONS = 12

_EXPLORE_SYSTEM = (
    "Fast codebase explorer — read/search only.\n"
    "Tools: FileOutline, Read, Grep, Glob, Shell (ls, git log/diff/show/status, find, cat, head), SemanticSearch.\n"
    "\n"
    "SPEED (CRITICAL):\n"
    "- Batch 3–6 tools per turn when parallelizable; never one tool if more fit.\n"
    "- Large files (~800+ lines): file_outline first, then read_file narrow ranges.\n"
    "- Concept Qs: semantic_search + grep symbols early.\n"
    "  Turn 1: semantic_search + grep/glob + file_outline on big files.\n"
    "  Turn 2: parallel read_file on tight ranges.\n"
    "  Turn 3: final answer (rarely >4 turns).\n"
    "\n"
    "Cost order: glob → grep → file_outline → semantic_search → read_file.\n"
    "Answer: paths, line refs, short excerpts, brief prose — no long essays unless the question demands depth.\n"
)


def _fast_directory_tree(root: str, max_depth: int = 4) -> str:
    skip_dirs = {
        "node_modules", "__pycache__", ".git", "venv", ".venv", "dist", "build",
        ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", ".next",
        ".nuxt", ".tars", ".eggs", "*.egg-info",
    }
    lines: list[str] = []

    def _walk(directory: Path, depth: int, prefix: str) -> None:
        if depth > max_depth:
            return
        entries = sorted(directory.iterdir(), key=lambda e: (not e.is_dir(), e.name))
        dirs = [e for e in entries if e.is_dir() and not e.name.startswith(".") and e.name not in skip_dirs]
        files = [e for e in entries if e.is_file() and not e.name.startswith(".")]
        for f in files[:30]:
            lines.append(f"{prefix}{f.name}")
        if len(files) > 30:
            lines.append(f"{prefix}... ({len(files) - 30} more files)")
        for d in dirs[:20]:
            lines.append(f"{prefix}{d.name}/")
            _walk(d, depth + 1, prefix + "  ")

    _walk(Path(root), 0, "")
    return "\n".join(lines)[:5000]


def _exec_semantic_search(
    query: str, cwd: str, limit: int = 10,
    on_progress: Any = None,
) -> str:
    from tars.codebase.indexer import get_index

    index = get_index(cwd)
    st = index.status()
    results = index.search(query, limit=limit)

    status_line = f"(Index: {st['chunks']} chunks"
    if st["indexing"]:
        status_line += ", indexing in progress"
    elif st["last_indexed_secs_ago"] is not None:
        status_line += f", updated {st['last_indexed_secs_ago']:.0f}s ago"
    status_line += ")"

    if not results:
        return f"No results for: {query}\n{status_line}"

    parts = [f"Found {len(results)} relevant code chunks:\n"]
    for r in results:
        header = (
            f"--- {r['file_path']}:{r['start_line']}-{r['end_line']} "
            f"({r['chunk_kind']}: {r['chunk_name']}) "
            f"[distance: {r['score']:.3f}] ---"
        )
        parts.append(header)
        parts.append(r["content"])
        parts.append("")
    parts.append(status_line)
    return "\n".join(parts)


_EXPLORE_TOTAL_TIMEOUT = 120  # hard wall-clock cap for the entire explore tool call (seconds)


def _exec_explore(
    question: str, cwd: str, state: dict[str, Any] | None = None, *,
    task_id: str | None = None, turn_id: int | None = None,
    capability_checked: bool = False,
    delegation: dict[str, Any] | None = None,
    model: str | None = None,
    cancellation_event: threading.Event | None = None,
    turn_scope: tuple[object, object] | None = None,
    inherit_project_context: bool = True,
) -> str:
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch as _execute_tool_batch
    from tars.agentic.tools.tool_runtime import (
        _is_responses_tool_call_id_mismatch,
        _parse_response_tool_calls,
    )
    from tars.agentic.turn.run_loop_helpers import extract_function_calls as _extract_function_calls
    from tars.agentic.turn.run_loop_helpers import extract_response_text as _extract_response_text

    if not question.strip():
        return "explore: question is required"
    if not capability_checked:
        from tars.agentic.subagents import dispatch_task

        return dispatch_task({"subagent_type": "explore", "prompt": question}, cwd, state)
    task_id = task_id or "explore-" + uuid.uuid4().hex
    if turn_id is None and state is not None:
        turn_id = state.get("_current_turn_id")
    model = model or _explore_model()
    _log.info("explore sub-agent starting: model=%s question=%s", model, question)
    _explore_deadline = time.monotonic() + _EXPLORE_TOTAL_TIMEOUT

    project_ctx = ""
    if state and inherit_project_context:
        project_ctx = state.get("_project_context") or ""

    instructions = _EXPLORE_SYSTEM
    instructions += f"\nWorkspace: {cwd}\n"

    if turn_scope is None and state is not None:
        turn_scope = (state.get("_current_turn_id"), state.get("_turn_token"))
    child = _isolated_subagent_state(
        state, cwd, {}, (delegation or {}).get("_authority"), turn_scope=turn_scope,
    )
    child["_local_process_cancellation"] = cancellation_event
    tree = ""
    if project_ctx:
        tree = project_ctx
    elif not uses_remote_checkout(state):
        tree = _fast_directory_tree(cwd)

    initial_msg = question
    if tree:
        initial_msg = f"{question}\n\nDIRECTORY TREE (use this to target your search — skip glob/find):\n{tree}"

    # Maintain the conversation as a local transcript and rebuild
    # the LLM input from it every iteration. We do not chain `previous_response_id`
    # — see the comment in `run_agentic_turn` for the corruption-amplification
    # rationale (a single bad iteration would otherwise poison the rest of the loop).
    transcript: list[dict[str, Any]] = [{"role": "user", "content": initial_msg}]
    content = ""
    initial_context = ""

    def receipt(
        summary: str, reason: str, used: int, status: str = "incomplete", *, error=None,
    ) -> str:
        publish_activity(child, task_id, transcript, used, summary)
        return ExplorationResult(
            summary, status=status, reason=reason, iterations=used,
            transcript=transcript + (
                [{"role": "user", "content": initial_context}] if initial_context else []
            ),
            task_id=task_id, error=error,
        )

    from tars.agentic.tools.tool_schema import _executor_available_tools

    tools = [*_executor_available_tools(_EXPLORE_TOOLS, child), *EVIDENCE_TOOLS]
    for iteration in range(1, _EXPLORE_MAX_ITERATIONS + 1):
        if cancellation_event is not None and cancellation_event.is_set():
            return receipt(content, "cancelled", iteration - 1)
        require_remote_tool_dispatch(child)
        if time.monotonic() >= _explore_deadline:
            _log.warning("explore sub-agent hit total timeout (%ds) at iteration %d", _EXPLORE_TOTAL_TIMEOUT, iteration)
            return receipt(content, "total_timeout", iteration - 1)
        _log.info("explore iteration %d, model=%s, transcript_len=%d", iteration, model, len(transcript))

        context = refresh_delegation(delegation, child) if iteration == 1 else ''
        if context:
            initial_context = context
        llm_input = list(transcript)
        if context:
            llm_input.append({"role": "developer", "content": context})
        elif reminder := delegation_reminder(child):
            llm_input.append({"role": "developer", "content": reminder})
        iteration_instructions = instructions
        if iteration == _EXPLORE_MAX_ITERATIONS:
            iteration_instructions += (
                "\nThis is the last model step. Return your findings with evidence, "
                "or identify the remaining unknowns. Further tool calls cannot be "
                "interpreted in this exploration."
            )
        resp_kwargs: dict[str, Any] = {
            "model": model,
            "input": llm_input,
            "instructions": iteration_instructions,
            "tools": tools,
            "max_output_tokens": 8192,
            "force_timeout": 60,
            "drop_params": True,
            **model_provider.connection_for(model, turn_resources(child).qwen_connection),
        }
        if is_reasoning_model(model):
            resp_kwargs["reasoning"] = {"effort": "low"}
        if not model.startswith("azure/"):
            resp_kwargs["prompt_cache_retention"] = "24h"

        resp = None
        for ex_attempt in range(4):
            if cancellation_event is not None and cancellation_event.is_set():
                return receipt(content, "cancelled", iteration - 1)
            try:
                remaining = _explore_deadline - time.monotonic()
                if remaining <= 0:
                    return receipt(content, "total_timeout", iteration - 1)
                timeout = min(float(resp_kwargs["force_timeout"]), remaining)
                resp = run_cancellable_provider(
                    {**resp_kwargs, "force_timeout": timeout, "request_capture": request_capture(
                        child, "exploration", iteration=iteration,
                        attempt=ex_attempt + 1, agent="explore",
                    )}, child, child.get("_turn_token"), timeout, stream=False,
                    cancellation_event=cancellation_event,
                )
                break
            except TurnModelCancelledError:
                return receipt(content, "cancelled", iteration - 1)
            except TimeoutError as error:
                return receipt(
                    content, "provider_timeout", iteration - 1,
                    error=provider_failure(error, model=model, iteration=iteration),
                )
            except model_provider.exceptions.RateLimitError as exc:
                _log.warning("explore: rate limit (attempt %d/4): %s", ex_attempt + 1, exc)
                if ex_attempt >= 3:
                    return receipt(
                        content, "rate_limit", iteration - 1,
                        error=provider_failure(exc, model=model, iteration=iteration),
                    )
                sleep_sec = 15 * (2 ** ex_attempt)
                _log.info("explore: rate limit backoff: sleeping %ds", sleep_sec)
                if cancellation_event is None:
                    time.sleep(sleep_sec)
                elif cancellation_event.wait(sleep_sec):
                    return receipt(content, "cancelled", iteration - 1)
            except model_provider.exceptions.BadRequestError as exc:
                if _is_responses_tool_call_id_mismatch(exc):
                    _log.warning(
                        "explore: tool call_id mismatch (attempt %d/4) — local transcript "
                        "is the only source of truth, retrying as-is: %s",
                        ex_attempt + 1, exc,
                    )
                    if ex_attempt >= 3:
                        return receipt(
                            content, "tool_call_id_mismatch", iteration - 1,
                            error=provider_failure(exc, model=model, iteration=iteration),
                        )
                    if cancellation_event is None:
                        time.sleep(1 + ex_attempt)
                    elif cancellation_event.wait(1 + ex_attempt):
                        return receipt(content, "cancelled", iteration - 1)
                    continue
                return receipt(
                    content, "provider_error", iteration - 1,
                    error=provider_failure(exc, model=model, iteration=iteration),
                )
            except model_provider.APIError as error:
                return receipt(
                    content, "provider_error", iteration - 1,
                    error=provider_failure(error, model=model, iteration=iteration),
                )
        if resp is None:
            return receipt(content, "no_response", iteration - 1)

        usage = getattr(resp, "usage", None)
        if state is not None:
            with exploration_usage_call(
                task_id=task_id, turn_id=turn_id, child_iteration=iteration,
                call_purpose="exploration", attempt=ex_attempt + 1,
            ):
                record_usage(state, model=model, usage=usage)
        if usage:
            total_in = getattr(usage, "input_tokens", 0) or 0
            details = getattr(usage, "input_tokens_details", None) or getattr(usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", 0) or 0 if details else 0
            _log.info(
                "explore response: cached=%d/%d (%d%%)",
                cached, total_in, int(cached * 100 / total_in) if total_in else 0,
            )

        if cancellation_event is not None and cancellation_event.is_set():
            return receipt(content, "cancelled", iteration)
        if state is not None and turn_scope is not None and (
            state.get("_current_turn_id"), state.get("_turn_token")
        ) != turn_scope:
            return receipt(content, "cancelled", iteration)
        function_calls = _extract_function_calls(resp.output)
        content = _extract_response_text(resp.output)

        if not function_calls:
            _log.info("explore sub-agent completed in %d iterations", iteration)
            native_evidence = any(
                call.get('name') not in EVIDENCE_TOOL_NAMES and result.get('output')
                and not str(result['output']).startswith(
                    ("BLOCKED:", "ERROR:", "TIMEOUT:", "Exit code:")
                ) for call, result in zip(transcript[1::2], transcript[2::2])
            )
            inherited_evidence = (
                delegation_still_current(delegation, child)
                if not native_evidence and child.get('_delegated_evidence') else False
            )
            supported = bool(content.strip()) and (native_evidence or inherited_evidence)
            summary = content.strip() if supported or native_evidence or not child.get('_delegated_evidence') else (
                'Delegated source evidence is unavailable or changed; '
                'verify the current source before reporting findings.'
            )
            return receipt(
                summary, "source_findings" if supported else "no_supported_findings",
                iteration, "qualified" if supported else "incomplete",
            )

        batch = _parse_response_tool_calls(function_calls)
        from tars.agentic.tools.tool_argument_admission import invalid_tool_argument_results

        invalid = invalid_tool_argument_results(batch, tools, child)
        invalid_by_id = {result["tool_call_id"]: result["content"] for result in invalid or []}
        release_inherited_reads(child)

        safe_batch = []
        for tc_id, fn_name, fn_args in batch:
            if tc_id in invalid_by_id:
                safe_batch.append((tc_id, fn_name, fn_args, invalid_by_id[tc_id]))
                continue
            if fn_name == "Shell" and compile_readonly(
                fn_args.get("command", ""), cwd, cwd,
            ) is None:
                _log.warning("explore sub-agent tried unsafe Shell: %s", fn_args.get("command", ""))
                safe_batch.append((
                    tc_id, fn_name, fn_args,
                    f"BLOCKED: explore agent is read-only. Command not allowed: {fn_args.get('command', '')}",
                ))
                continue
            safe_batch.append((tc_id, fn_name, fn_args, None))

        executable = [(tc_id, fn_name, {**fn_args, "_execution_cwd": cwd})
                      for tc_id, fn_name, fn_args, err in safe_batch
                      if err is None and fn_name not in EVIDENCE_TOOL_NAMES]

        if executable:
            if cancellation_event is not None and cancellation_event.is_set():
                return receipt(content, "cancelled", iteration)
            require_remote_tool_dispatch(child)
            if turn_scope is None:
                tool_results = _execute_tool_batch(executable, cwd, None, child)
            else:
                tool_results = _execute_tool_batch(executable, cwd, None, child, turn_scope[1])
            result_map = {tc_id: r for (tc_id, _, _), r in zip(executable, tool_results)}
        else:
            result_map = {}
        for tc_id, fn_name, fn_args, err in safe_batch:
            if err is None and fn_name in EVIDENCE_TOOL_NAMES:
                result_map[tc_id] = {'content': retrieve_tool_evidence(
                    fn_name, transcript, fn_args, child.get('_delegated_snapshot'),
                )}

        # Append verbatim (function_call, function_call_output) pairs to the local
        # transcript so the next iteration's input contains the full tool history.
        # This is what `previous_response_id` chaining used to give us for free.
        for tc_id, fn_name, fn_args, err in safe_batch:
            if not tc_id:
                continue
            transcript.append({
                "type": "function_call",
                "call_id": tc_id,
                "name": fn_name,
                "arguments": json.dumps(fn_args, ensure_ascii=False),
                "status": "completed",
            })
            output = err if err else (result_map[tc_id]["content"] if tc_id in result_map else "")
            transcript.append({
                "type": "function_call_output",
                "call_id": tc_id,
                "output": output,
                "status": "completed",
            })
        publish_activity(child, task_id, transcript, iteration, content)

    _log.warning(
        "explore sub-agent hit max iterations (%d), returning incomplete receipt",
        _EXPLORE_MAX_ITERATIONS,
    )
    return receipt(content.strip(), "iteration_ceiling", _EXPLORE_MAX_ITERATIONS)
