"""Shared LLM agent-loop runner for sub-agents.

Both `shell` and `general` (and any future sub-agent type that wraps a single
LLM-driven tool loop) run the SAME loop with different tool sets, system
prompts, and iteration caps. Keeping the loop here means bug fixes (timeout
handling, response-id threading, tool-result wiring) stay in one place.

Provider continuity and local replay stay task-local. There is one model
future per iteration, with no parallel speculation or hidden reviewer.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from typing import Any

from tars import model_provider
from tars.agentic.model.llm_retry import TurnModelCancelledError
from tars.agentic.model.token_reservation import RequestCapacityError
from tars.agentic.subagents.activity import publish_activity
from tars.agentic.subagents.checkpoint import IncompleteTask, StaleContinuationError
from tars.agentic.subagents.delegated_evidence import (
    delegation_reminder,
    refresh_delegation,
    release_inherited_reads,
)
from tars.agentic.subagents.evidence_context import retain_retrieval
from tars.agentic.subagents.model_continuity import (
    call_child_model,
    provider_failure,
    record_child_outputs,
    record_child_response,
    reset_child_continuity,
)
from tars.agentic.subagents.progress import (
    PROGRESS_INSTRUCTIONS,
    PROGRESS_TOOL,
    PROGRESS_TOOL_NAME,
    prepare_progress_batch,
)
from tars.agentic.subagents.receipt import checkpoint_handoff
from tars.agentic.subagents.replay_context import (
    EVIDENCE_TOOL_NAMES,
    EVIDENCE_TOOLS,
    record_dispatch_history,
    retrieve_tool_evidence,
)
from tars.server.remote_tool_inbox import require_remote_tool_dispatch

MAX_CUMULATIVE_ITERATIONS = 256

_log = logging.getLogger("tars.subagents.runner")

_SKILL_CATALOG_HINT = (
    "\n(Call ReadSkill with an exact catalog name to load it. Do not reload an active skill.)\n"
)


def _skill_state_for_subagent(state: dict[str, Any] | None) -> dict[str, Any]:
    """Skill keys `ReadSkill` needs, with the activation-mutated runtime copied so a
    sub-agent's skill choices never become sticky parent context or widget state."""
    if not isinstance(state, dict):
        return {}
    inherited: dict[str, Any] = {}
    for key in ("_skills_content_by_name", "_skills_content_by_path"):
        value = state.get(key)
        if isinstance(value, dict):
            inherited[key] = value
    runtime = state.get("_skills_runtime")
    if isinstance(runtime, dict):
        inherited["_skills_runtime"] = copy.deepcopy(runtime)
    return inherited


def _subagent_instructions(
    *,
    system: str,
    cwd: str,
    state: dict[str, Any] | None,
    skills_state: dict[str, Any],
    scope_state: dict[str, Any] | None = None,
) -> str:
    from tars.agentic.context.workspace_guidance import binding_workspace_guidance
    from tars.agentic.workspace.shell_tools import local_shell_context

    instructions = system + f"\nWorking directory: {cwd}\n"
    shell_context = local_shell_context(state)
    if shell_context:
        instructions += shell_context + "\n"
    guidance_state = dict(state or {})
    for key in ("_workspace_files", "_root_agent_docs", "_workspace_guidance_unavailable"):
        if scope_state is not None and key in scope_state:
            guidance_state[key] = scope_state[key]
    instructions += "\n".join(binding_workspace_guidance(guidance_state, cwd=cwd))
    skills_index = str(state.get("_skills_index") or "") if isinstance(state, dict) else ""
    if skills_index and skills_state.get("_skills_content_by_name"):
        instructions += "\n" + skills_index + _SKILL_CATALOG_HINT
    source = scope_state if scope_state is not None else state or {}
    scope = source.get("_primary_turn_scope") or {}
    if scope:
        records = scope.get("constraint_records")
        restrictions = (
            [{"quote": record["quote"], "scope": record["scope"]} for record in records]
            if records is not None else [
                {"quote": entry.get("text"), "scope": "historical"}
                for entry in scope.get("prior_instructions") or []
                if entry.get("scope") == "historical"
            ]
        )
        instructions += (
            "\n<delegated_user_scope>\nPreserve the current parent-user restrictions "
            "below. Historical work is not a current demand. Explicitly retired user "
            "restrictions do not govern this continuation. Keep independent limits of "
            "your assigned question; the parent owns the broader outcome. Use local "
            "TodoWrite planning, not the parent's tree.\n"
            + json.dumps({
                "restrictions": restrictions,
                "retired_user_restrictions": source.get("_retired_user_restrictions") or [],
            }, ensure_ascii=False).replace("<", "\\u003c")
            + "\n</delegated_user_scope>\n"
        )
    return instructions


def _isolated_subagent_state(
    state: dict[str, Any] | None, cwd: str, skills_state: dict[str, Any], authority=None,
    turn_scope: tuple[object, object] | None = None,
) -> dict[str, Any]:
    """Create one child state; only explicit remote transport objects are shared."""
    child: dict[str, Any] = {
        "working_dir": cwd,
        "_reads_this_turn": {},
        "_read_results_this_turn": {},
        "_str_replace_streak": {},
        "_dedup_search_seen": {},
        "_task_list": {},
        "_turn_function_chain": [],
        **skills_state,
    }
    if state is not None:
        from tars.agentic.objective.objective_result_fence import receipt_owner

        for key in ("_workspace_files", "_root_agent_docs", "_workspace_guidance_unavailable"):
            if key in state:
                child[key] = copy.deepcopy(state[key])
        owner = receipt_owner(state)
        child["_local_process_owner"] = lambda: owner
    _bind_subagent_authority(child, state, authority)
    _refresh_subagent_transport(child, state, turn_scope)
    return child


def _bind_subagent_authority(
    child: dict[str, Any], state: dict[str, Any] | None, authority=None,
) -> None:
    """Freeze server-owned authority separately from child history and evidence."""
    from tars.agentic.objective.objective_result_fence import capture_origin, receipt_owner
    from tars.agentic.objective.objective_storage import storage_for_state

    if state is None:
        return
    from tars.execution_policy import inherit_policy

    inherit_policy(child, state, str(child.get("working_dir") or state.get("working_dir") or ""))
    parent = receipt_owner(state)
    for key in (
        "_current_turn_uid", "_current_turn_id", "_mode", "chat_mode", "_review_task",
        "_llm_request_store", "_llm_request_failure_sink", "session_id",
    ):
        if key in parent:
            child[key] = parent[key]
    old_scope = child.get("_primary_turn_scope") or {}
    current_scope = (
        authority.get("primary_scope_snapshot") if authority is not None
        else parent.get("_primary_turn_scope")
    )
    if current_scope is not None:
        child["_primary_turn_scope"] = copy.deepcopy(current_scope)
        if authority is None and current_scope.get("constraint_records") is not None:
            current = {record["quote"] for record in current_scope["constraint_records"]}
            child["_retired_user_restrictions"] = [
                record["quote"] for record in old_scope.get("constraint_records") or []
                if record["quote"] not in current
            ]
    storage = storage_for_state(state)
    child["_objective_storage_provider"] = lambda: storage
    if storage is None:
        return
    if authority is not None:
        from tars.agentic.objective.objective_result_fence import require_delegation

        require_delegation({"_objective_delegation": authority})
    origin = authority or capture_origin(state, "delegation")
    records = [entry for entry in parent.get("history", []) if isinstance(entry, dict)
               and entry.get("role") == "user" and entry.get("turn_uid") == origin["turn_id"]]
    child.update({
        "session_id": origin["session_id"], "_current_turn_uid": origin["turn_id"],
        "_current_turn_id": parent.get("_current_turn_id"),
        "_objective_delegation": {
            **origin, "storage": storage, "parent": parent,
            "user_record": copy.deepcopy(records[0]),
        },
        "_objective_result_origins": parent.setdefault("_objective_result_origins", {}),
    })
    from tars.agentic.primary.primary_authority import authority_stamp
    tree = storage.runtime(origin["session_id"]).resume()
    root_id = authority.get("scope_root_id") if authority is not None else tree.focused_root_id
    stamp = (
        authority.get("primary_authority") if authority is not None
        else authority_stamp(parent, tree, root_id)
    )
    if stamp is not None:
        child["_objective_delegation"].update(
            primary_authority=stamp, scope_root_id=root_id,
            primary_scope_snapshot=copy.deepcopy(child.get("_primary_turn_scope") or {}),
        )
    for key in ("_session_journal", "_session_checkpoint", "_mode", "chat_mode", "_review_task"):
        if key in parent:
            child[key] = parent[key]


def _refresh_subagent_transport(
    child: dict[str, Any], state: dict[str, Any] | None,
    turn_scope: tuple[object, object] | None = None,
) -> None:
    """Rebind turn-owned transport without replacing saved child evidence."""
    if state is not None:
        from tars.runtime_context import turn_resources

        if turn_scope is not None and (
            state.get("_current_turn_id"), state.get("_turn_token")
        ) != turn_scope:
            from tars.server.remote_tool_inbox import RemoteToolWaitCancelledError

            raise RemoteToolWaitCancelledError("Subagent's originating turn was superseded")
        turn_resources(child).qwen_connection = turn_resources(state).qwen_connection
        if state.get("_remote_execution_required"):
            from tars.server.remote_tool_inbox import _inbox_bucket

            child["_remote_inbox_session_id"] = (
                state.get("_remote_inbox_session_id") or state.get("session_id") or state.get("id")
            )
            child["_tool_result_inbox"] = _inbox_bucket(state)
        else:
            child.pop("_remote_inbox_session_id", None)
            child.pop("_tool_result_inbox", None)
        for key in (
            "_tool_result_queue",
            "_tool_result_broker",
            "_tool_calls_pending",
            "_signal_sse",
            "_sse_wake",
            "_remote_execution_required",
            "_remote_executor_tools",
            "_remote_executor_tools_turn_uid",
            "_turn_token",
            "_remote_tool_dispatch_allowed",
            "_on_progress",
            "_session_id",
        ):
            if key in state:
                child[key] = state[key]
            else:
                child.pop(key, None)
        if turn_scope is not None:
            parent_guard = state.get("_remote_tool_dispatch_allowed")

            def turn_is_live():
                return (
                    (state.get("_current_turn_id"), state.get("_turn_token")) == turn_scope
                    and (not callable(parent_guard) or parent_guard())
                )

            child["_remote_tool_dispatch_allowed"] = turn_is_live


def run_loop(
    *,
    prompt: str,
    cwd: str,
    model: str,
    system: str,
    tools: list[dict[str, Any]],
    max_iterations: int,
    total_timeout: int,
    per_llm_timeout: int,
    label: str,
    state: dict[str, Any] | None = None,
    checkpoint: dict[str, Any] | None = None,
    cancellation_event: threading.Event | None = None,
    delegation: dict[str, Any] | None = None,
    continuation: dict[str, Any] | None = None,
    task_id: str | None = None,
    turn_id: int | None = None,
    turn_scope: tuple[object, object] | None = None,
) -> str:
    """Run a single LLM-driven sub-agent loop. Returns the model's final text.

    `state` is the parent session state. Sub-agent token usage is recorded
    onto it so the PR footer delta includes parent + sub-agent work since the
    previous PR checkpoint, not just the orchestrator.
    """
    from tars.agentic.tools.tool_batch_entry import execute_tool_batch as _execute_tool_batch
    from tars.agentic.tools.tool_runtime import _parse_response_tool_calls
    from tars.agentic.turn.run_loop_helpers import extract_function_calls as _extract_function_calls
    from tars.agentic.turn.run_loop_helpers import extract_response_text as _extract_response_text

    if turn_scope is None and state is not None:
        turn_scope = (state.get("_current_turn_id"), state.get("_turn_token"))
    if state is not None and turn_scope is not None and (
        state.get("_current_turn_id"), state.get("_turn_token")
    ) != turn_scope:
        raise StaleContinuationError("Subagent continuation was superseded before execution")
    if checkpoint:
        from tars.agentic.subagents.checkpoint import admission_error

        error = checkpoint.get("continuation_error", "") or admission_error(
            checkpoint["iterations"], continuation
        )
        if checkpoint.get("consumed"):
            error = "Continuation checkpoint already consumed."
        if error:
            raise ValueError(error)
        checkpoint["consumed"] = True
    deadline = checkpoint["deadline"] if checkpoint else time.monotonic() + total_timeout * 4
    _log.info("%s sub-agent starting: model=%s prompt=%s", label, model, prompt[:160])

    skills_state = _skill_state_for_subagent(state)
    # Retain exact evidence locally; model input is a bounded projection, never the ledger.
    transcript = checkpoint["transcript"] if checkpoint else [{"role": "user", "content": prompt}]
    content = checkpoint.get("summary", "") if checkpoint else ""
    tools = [tool for tool in tools
             if tool.get("name") not in EVIDENCE_TOOL_NAMES | {PROGRESS_TOOL_NAME}]
    sub_state = (
        checkpoint["child"] if checkpoint else _isolated_subagent_state(
            state, cwd, skills_state, (delegation or {}).get("_authority"), turn_scope,
        )
    )
    sub_state["_local_process_cancellation"] = cancellation_event
    if checkpoint:
        # Only an admitted explicit continuation can create fresh current-turn authority.
        _bind_subagent_authority(sub_state, state)
        reset_child_continuity(sub_state)
    _refresh_subagent_transport(sub_state, state, turn_scope)
    from tars.agentic.tools.tool_schema import _executor_available_tools

    tools = _executor_available_tools(tools, sub_state) + [*EVIDENCE_TOOLS, PROGRESS_TOOL]
    iterations_used = checkpoint["iterations"] if checkpoint else 0
    if continuation:
        sub_state["_subagent_continuation"] = dict(continuation)
    sub_state["_delegated_tool_names"] = [tool["name"] for tool in tools]
    instructions = _subagent_instructions(
        system=system, cwd=cwd, state=state, skills_state=skills_state, scope_state=sub_state,
    ) + PROGRESS_INSTRUCTIONS
    guidance_version = int(sub_state.get("_workspace_guidance_version") or 0)

    def handoff(reason: str, used: int) -> IncompleteTask:
        publish_activity(sub_state, task_id, transcript, used, content)
        saved = {
            "transcript": transcript,
            "child": sub_state,
            "iterations": used,
            "summary": content,
            "deadline": deadline,
        }
        return checkpoint_handoff(
            label=label, reason=reason, saved=saved,
            max_cumulative_iterations=MAX_CUMULATIVE_ITERATIONS,
            resume_kwargs=dict(
                prompt=prompt, cwd=cwd, model=model, system=system, tools=tools,
                max_iterations=max_iterations, total_timeout=total_timeout,
                per_llm_timeout=per_llm_timeout, label=label, state=state,
                cancellation_event=cancellation_event, delegation=delegation,
                task_id=task_id, turn_id=turn_id,
            ),
        )

    allowance = min(max_iterations, max(0, MAX_CUMULATIVE_ITERATIONS - iterations_used))
    for iteration in range(1, allowance + 1):
        if cancellation_event is not None and cancellation_event.is_set():
            return ""
        if state is not None:
            require_remote_tool_dispatch(state)
        if time.monotonic() >= deadline:
            _log.warning("%s sub-agent total-timeout at iteration %d", label, iteration)
            return handoff(f"timed out after {total_timeout}s", iterations_used + iteration - 1)

        _refresh_subagent_transport(sub_state, state, turn_scope)
        require_remote_tool_dispatch(sub_state)
        from tars.agentic.objective.objective_result_fence import capture_origin, require_origin
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        model_origin = capture_origin(
            sub_state, f"subagent-model:{iterations_used + iteration}", primary_context=True,
        )
        context = refresh_delegation(delegation, sub_state) if iteration == 1 else ''
        context = context or delegation_reminder(sub_state)

        if cancellation_event is not None and cancellation_event.is_set():
            return ""
        if state is not None and turn_scope is not None and (
            state.get("_current_turn_id"), state.get("_turn_token")
        ) != turn_scope:
            return ""
        try:
            resp = call_child_model(
                child=sub_state, parent=state, model=model, transcript=transcript, summary=content,
                iteration=iterations_used + iteration, continuation=continuation, context=context,
                instructions=instructions, tools=tools, label=label, deadline=deadline,
                per_llm_timeout=per_llm_timeout, task_id=task_id, turn_id=turn_id, origin=model_origin,
            )
        except TurnModelCancelledError:
            return handoff("cancelled during provider request", iterations_used + iteration - 1)
        except (TimeoutError, model_provider.APIError, RequestCapacityError) as error:
            sub_state["_subagent_provider_failure"] = provider_failure(
                error, model=model, iteration=iterations_used + iteration,
            )
            reason = (
                "model request exceeded context capacity"
                if isinstance(error, RequestCapacityError) else "provider request failed"
            )
            return handoff(reason, iterations_used + iteration - 1)
        sub_state.pop("_subagent_provider_failure", None)
        if cancellation_event is not None and cancellation_event.is_set():
            return ""
        try:
            require_origin(sub_state, model_origin)
        except ObjectiveRuntimeError:
            from tars.agentic.objective.objective_result_fence import preserve_observation

            preserve_observation(
                sub_state, {"content": getattr(resp, "output", resp)}, model_origin,
                "stale delegated model response",
            )
            raise
        if state is not None and turn_scope is not None and (
            state.get("_current_turn_id"), state.get("_turn_token")
        ) != turn_scope:
            return ""
        if state is not None:
            require_remote_tool_dispatch(state)
        function_calls = _extract_function_calls(resp.output)
        response_text = _extract_response_text(resp.output)
        if response_text.strip():
            content = response_text

        if not function_calls:
            publish_activity(sub_state, task_id, transcript, iterations_used + iteration, content)
            _log.info("%s sub-agent finished in %d iterations", label, iteration)
            if not response_text.strip():
                return handoff("returned no summary", iterations_used + iteration)
            return content.strip()
        batch = _parse_response_tool_calls(function_calls)
        record_child_response(sub_state, resp, iterations_used + iteration, [
            call_id for call_id, _, _ in batch if call_id
        ])
        from tars.agentic.tools.tool_argument_admission import invalid_tool_argument_results

        invalid = invalid_tool_argument_results(batch, tools, sub_state)
        release_inherited_reads(sub_state)
        dispatched_batch, progress_results = (
            ([], {result["tool_call_id"]: result for result in invalid})
            if invalid is not None else prepare_progress_batch(batch, transcript, sub_state)
        )
        executable = [
            (tc_id, fn_name, {**fn_args, "_execution_cwd": cwd})
            for tc_id, fn_name, fn_args in dispatched_batch
            if fn_name not in EVIDENCE_TOOL_NAMES
        ]
        _refresh_subagent_transport(sub_state, state, turn_scope)
        if cancellation_event is not None and cancellation_event.is_set():
            return ""
        if not executable:
            tool_results = []
        elif turn_scope is None:
            tool_results = _execute_tool_batch(executable, cwd, None, sub_state)
        else:
            tool_results = _execute_tool_batch(
                executable, cwd, None, sub_state, turn_scope[1],
            )
        if "_objective_delegation" in sub_state:
            from tars.agentic.objective.objective_result_fence import preserve_observation

            for result in tool_results:
                if not result.get("objective_stale"):
                    preserve_observation(
                        sub_state, result,
                        sub_state["_objective_result_origins"].get(result.get("tool_call_id")),
                        "delegated tool receipt; child evidence remains isolated",
                    )
        record_dispatch_history(sub_state, executable, tool_results, iterations_used + iteration)
        result_map = {tc_id: r for (tc_id, _, _), r in zip(executable, tool_results)}
        result_map.update(progress_results)
        for tc_id, fn_name, fn_args in batch:
            if invalid is None and fn_name in EVIDENCE_TOOL_NAMES:
                result_map[tc_id] = {"content": retrieve_tool_evidence(
                    fn_name, transcript, fn_args, sub_state.get('_delegated_snapshot'),
                )}

        # Canonical pairs are retained unchanged, including failures and exact source text.
        sub_state["_last_batch_start_exchange"] = (len(transcript) - 1) // 2 + 1
        for tc_id, fn_name, fn_args in batch:
            if not tc_id:
                continue
            if invalid is None and fn_name in EVIDENCE_TOOL_NAMES:
                retain_retrieval(
                    sub_state, transcript, fn_name, result_map[tc_id]["content"],
                    (len(transcript) - 1) // 2 + 1,
                )
            transcript.append(
                {
                    "type": "function_call",
                    "call_id": tc_id,
                    "name": fn_name,
                    "arguments": json.dumps(fn_args, ensure_ascii=False),
                    "status": "completed",
                }
            )
            transcript.append(
                {
                    "type": "function_call_output",
                    "call_id": tc_id,
                    "output": result_map[tc_id]["content"] if tc_id in result_map else "",
                    "status": "completed",
                }
            )
        record_child_outputs(sub_state, [call_id for call_id, _, _ in batch if call_id])
        next_guidance_version = int(sub_state.get("_workspace_guidance_version") or 0)
        if guidance_version != next_guidance_version:
            instructions = _subagent_instructions(
                system=system, cwd=cwd, state=state, skills_state=skills_state, scope_state=sub_state,
            ) + PROGRESS_INSTRUCTIONS
            guidance_version = next_guidance_version
        publish_activity(sub_state, task_id, transcript, iterations_used + iteration, content)

    _log.warning("%s sub-agent hit max iterations (%d)", label, max_iterations)
    return handoff(f"reached segment allowance ({allowance})", iterations_used + allowance)
