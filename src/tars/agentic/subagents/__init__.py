"""Sub-agent dispatch for the `task` tool.

The main agent invokes `task(subagent_type=..., prompt=..., ...)`. We route to
the appropriate runner here. Each runner is in its own module so the surface
stays tight and modular.

Built-in subagent types:
- `explore` (default): read-only codebase Q&A. Delegates to the existing
  `_exec_explore` for full backwards compatibility.
- `shell`: long-running multi-step bash + edit task in an isolated context.
- `best_of_n`: run N independent attempts in temp working copies, return diffs.
- `general`: broad tool-capable helper for mixed investigation + edits.

Custom subagent profiles:
- Optional `.tars/subagents.json` (project) and `~/.tars/subagents.json`
  (global) can declare profile aliases that resolve to a built-in base type.
- Project profiles override global profiles with the same name.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tars.agentic.subagents.background_delivery import register_background_delivery
from tars.agentic.subagents.checkpoint import IncompleteTask
from tars.agentic.subagents.delegated_evidence import capture_delegation
from tars.agentic.subagents.dispatch_runners import (
    run_best_of_n,
    run_general_subagent,
    run_shell_subagent,
)
from tars.agentic.subagents.exploration_contract import ExplorationResult
from tars.agentic.subagents.profiles import (
    BUILTIN_SUBAGENT_TYPES as _BUILTIN_SUBAGENT_TYPES,
)
from tars.agentic.subagents.profiles import (
    _apply_prompt_profile,
    _load_subagent_profiles,
    _resolve_subagent_type,
    _valid_subagent_types,
)
from tars.agentic.subagents.registry import (
    await_task as registry_await_task,
)
from tars.agentic.subagents.registry import (
    cancel_task,
    register_paused,
    spawn_background,
)
from tars.agentic.subagents.workspace_lifecycle import record_workspace, record_workspace_completion
from tars.agentic.subagents.worktrees import (
    WorktreeAllocationError,
    remove_isolated_worktree,
)
from tars.agentic.subagents.worktrees import (
    isolated_workspace_for as _isolated_workspace_for,
)
from tars.agentic.subagents.worktrees import (
    workspace_summary as _workspace_summary,
)
from tars.hooks import get_registry

_log = logging.getLogger("tars.subagents")

VALID_SUBAGENT_TYPES = _BUILTIN_SUBAGENT_TYPES


def _foreground_runner(
    subagent_type: str,
    prompt: str,
    cwd: str,
    state: dict[str, Any] | None,
    args: dict[str, Any],
) -> Callable[[threading.Event | None], str]:
    if subagent_type == "explore":
        from tars.agentic.workspace.explore_tool import _exec_explore

        return lambda cancellation_event=None: _exec_explore(
            prompt, cwd, state, task_id=args["_usage_task_id"],
            turn_id=args["_usage_turn_id"], capability_checked=True,
            delegation=args.get("_delegation"), model=args.get("model"),
            cancellation_event=cancellation_event,
            turn_scope=args.get("_turn_scope"),
            inherit_project_context=args.get("base_ref") is None,
        )
    if subagent_type == "shell":
        model = args.get("model")
        if model is None:
            return lambda cancellation_event=None: run_shell_subagent(
                prompt, cwd, state, cancellation_event=cancellation_event,
                delegation=args.get("_delegation"),
                task_id=args["_usage_task_id"], turn_id=args["_usage_turn_id"],
                turn_scope=args.get("_turn_scope"),
            )
        return lambda cancellation_event=None: run_shell_subagent(
            prompt, cwd, state, model=model, cancellation_event=cancellation_event,
            delegation=args.get("_delegation"),
            task_id=args["_usage_task_id"], turn_id=args["_usage_turn_id"],
            turn_scope=args.get("_turn_scope"),
        )
    if subagent_type == "general":
        model = args.get("model")
        if model is None:
            return lambda cancellation_event=None: run_general_subagent(
                prompt, cwd, state, cancellation_event=cancellation_event,
                delegation=args.get("_delegation"),
                task_id=args["_usage_task_id"], turn_id=args["_usage_turn_id"],
                turn_scope=args.get("_turn_scope"),
            )
        return lambda cancellation_event=None: run_general_subagent(
            prompt, cwd, state, model=model, cancellation_event=cancellation_event,
            delegation=args.get("_delegation"),
            task_id=args["_usage_task_id"], turn_id=args["_usage_turn_id"],
            turn_scope=args.get("_turn_scope"),
        )
    if subagent_type == "best_of_n":
        attempts = int(args.get("attempts") or 3)
        return lambda cancellation_event=None: run_best_of_n(
            prompt, cwd, attempts=attempts, state=state, cancellation_event=cancellation_event,
            delegation=args.get("_delegation"),
        )
    raise ValueError(f"unknown subagent_type: {subagent_type}")


def dispatch_task(args: dict[str, Any], cwd: str, state: dict[str, Any] | None = None) -> str:
    turn_scope = (
        (state.get("_current_turn_id"), state.get("_turn_token")) if state is not None else None
    )
    requested_type = (args.get("subagent_type") or "explore").strip().lower()
    prompt = (args.get("prompt") or "").strip()
    if not prompt:
        return "task: 'prompt' is required and cannot be empty"

    profiles = _load_subagent_profiles(cwd)
    valid_types = _valid_subagent_types(cwd)
    resolved_type, profile = _resolve_subagent_type(requested_type, profiles)
    if resolved_type not in _BUILTIN_SUBAGENT_TYPES:
        return (
            f"task: unknown subagent_type {requested_type!r}. Valid types: {', '.join(valid_types)}"
        )

    run_args = dict(args)
    if isinstance(run_args.get("model"), str):
        model = run_args["model"].strip()
        if model in {"", "default"}:
            run_args.pop("model")
        else:
            run_args["model"] = model
    if isinstance(run_args.get("base_ref"), str):
        base_ref = run_args["base_ref"].strip()
        if base_ref:
            run_args["base_ref"] = base_ref
        else:
            run_args.pop("base_ref")
    if profile:
        profile_model = profile.get("model")
        if profile_model is not None:
            if not isinstance(profile_model, str) or not profile_model.strip():
                return f"task: profile {requested_type!r} has an invalid model"
            if resolved_type not in {"explore", "shell", "general"}:
                return (
                    f"task: profile {requested_type!r} specifies a model, but "
                    f"base {resolved_type!r} does not support model selection"
                )
        prompt = _apply_prompt_profile(profile, prompt)
        max_prompt_chars = int(profile.get("max_prompt_chars") or 0)
        if max_prompt_chars > 0 and len(prompt) > max_prompt_chars:
            return (
                f"task: profile {requested_type!r} max_prompt_chars exceeded "
                f"({len(prompt)} > {max_prompt_chars})"
            )
        if "model" not in run_args and isinstance(profile.get("model"), str):
            run_args["model"] = profile["model"].strip()
        if "attempts" not in run_args and isinstance(profile.get("default_attempts"), int):
            run_args["attempts"] = int(profile["default_attempts"])
        if "run_in_background" not in run_args and isinstance(
            profile.get("default_run_in_background"), bool
        ):
            run_args["run_in_background"] = bool(profile["default_run_in_background"])

    from tars.remote_execution_capabilities import remote_tool_unavailable

    unavailable = remote_tool_unavailable(
        state, "Task", {"subagent_type": resolved_type, "base_ref": run_args.get("base_ref")},
    )
    if unavailable:
        return f"task: {unavailable}"

    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    primary = primary_scope_for_state(state or {}) is not None

    if "model" in run_args:
        if not isinstance(run_args["model"], str) or not run_args["model"].strip():
            return "task: model must be a nonempty model identifier"
        if resolved_type not in {"explore", "shell", "general"}:
            return f"task: {resolved_type!r} does not support model selection"
        run_args["model"] = run_args["model"].strip()
    elif resolved_type in {"explore", "shell", "general"} and state:
        from tars.agentic.model.session_model import session_model_for_state

        model_setting = {
            "explore": "TARS_EXPLORE_MODEL",
            "shell": "TARS_SHELL_MODEL",
            "general": "TARS_GENERAL_SUBAGENT_MODEL",
        }[resolved_type]
        selected = session_model_for_state(state) or os.environ.get(model_setting, "").strip()
        runtime = state.get("_active_model_runtime")
        if (
            not selected and type(state.get("_current_turn_id")) is int
            and isinstance(runtime, dict)
            and runtime.get("turn_id") == state.get("_current_turn_id")
        ):
            selected = runtime.get("model")
        if isinstance(selected, str) and selected.strip():
            run_args["model"] = selected.strip()

    if primary and resolved_type in {"explore", "shell", "general"}:
        from tars import model_provider
        from tars.agentic.model.model_routing import _model_coding, _model_light
        from tars.agentic.turn.turn_outcome import record_execution_event
        from tars.runtime_context import turn_resources

        selected = run_args.get("model") or (
            _model_light() if resolved_type == "explore" else _model_coding()
        )
        try:
            model_provider.connection_for(selected, turn_resources(state).qwen_connection)
        except model_provider.ModelConfigurationError as error:
            _log.exception("subagent was not started: invalid model configuration")
            record_execution_event(
                state, "subagent_not_started", model=selected,
                error_type=type(error).__name__, error_detail=str(error),
            )
            return f"ERROR: task was not started: {error}"
        run_args["model"] = selected

    hook_state = state if isinstance(state, dict) else {}
    hooks = get_registry()
    hooks.emit_event(
        "subagent.task.requested",
        hook_state,
        {
            "requested_type": requested_type,
            "resolved_type": resolved_type,
            "profile": requested_type if profile else None,
            "run_in_background": bool(run_args.get("run_in_background")),
        },
    )

    task_id = "bg-" + uuid.uuid4().hex if run_args.get("run_in_background") else (
        "task-" + uuid.uuid4().hex
    )
    workspace_result = _isolated_workspace_for(
        resolved_type, cwd, state, base_ref=run_args.get("base_ref"),
    )
    if isinstance(workspace_result, str):
        return workspace_result
    task_cwd, workspace = workspace_result
    record_workspace(state, task_id, workspace, cwd)
    on_finished = (
        (lambda task: record_workspace_completion(state, task))
        if state is not None and workspace is not None else None
    )
    if state is not None and (
        state.get("_current_turn_id"), state.get("_turn_token")
    ) != turn_scope:
        record_workspace(state, task_id, workspace, cwd, status="cancelled")
        message = "task: originating turn was superseded before subagent dispatch"
        return message + (f"; retained workspace owner: {task_id}. "
                          + _workspace_summary(workspace) if workspace else "")
    run_args.update(
        _usage_task_id=task_id,
        _usage_turn_id=state.get("_current_turn_id") if state is not None else None,
        _turn_scope=turn_scope,
    )
    run_args["_delegation"] = capture_delegation(state, cwd, task_id, args["prompt"].strip())
    runner = _foreground_runner(resolved_type, prompt, task_cwd, state, run_args)

    if not run_args.get("run_in_background"):
        started = time.monotonic()
        cancellation_event = threading.Event()
        result = runner(cancellation_event)
        hooks.emit_event(
            (
                "subagent.task.paused"
                if isinstance(result, IncompleteTask)
                else "subagent.task.incomplete"
                if isinstance(result, ExplorationResult) and result.status == "incomplete"
                else "subagent.task.completed"
            ),
            hook_state,
            {
                "requested_type": requested_type,
                "resolved_type": resolved_type,
                "profile": requested_type if profile else None,
                "task_id": task_id,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            },
        )
        if not isinstance(result, IncompleteTask):
            record_workspace(
                state, task_id, workspace, cwd,
                status="incomplete" if isinstance(result, ExplorationResult)
                and result.status == "incomplete" else "completed",
            )
            release_hint = (
                f"Task workspace owner: {task_id}. After handoff, use AwaitShell "
                "action.kind=release_workspace to release its clean checkout.\n"
                if workspace else ""
            )
            if isinstance(result, ExplorationResult) and workspace:
                return json.dumps({
                    **json.loads(result),
                    "workspace": {"path": workspace.path, "branch": workspace.branch},
                    "task_id": task_id,
                }, ensure_ascii=False)
            return _workspace_summary(workspace) + release_hint + result
        task = register_paused(
            resolved_type,
            prompt,
            result,
            task_id=task_id,
            workspace_path=workspace.path if workspace else None,
            branch=workspace.branch if workspace else None,
            cancellation_event=cancellation_event,
            owner_session_id=(state.get("session_id") or state.get("id")) if state else None,
            on_finished=on_finished,
        )
        if state is not None and not register_background_delivery(state, task.task_id, scope=turn_scope):
            cancel_task(task.task_id, owner_session_id=task.owner_session_id)
            record_workspace_completion(state, task)
        return json.dumps(registry_await_task(task.task_id, block_until_ms=0, include_output=False))

    registration_ready = threading.Event()

    def _bg(_output_file: Path, cancellation_event: threading.Event) -> str:
        registration_ready.wait()
        if cancellation_event.is_set() or (
            state is not None and (
                state.get("_current_turn_id"), state.get("_turn_token")
            ) != turn_scope
        ):
            return ""
        return runner(cancellation_event)

    try:
        task = spawn_background(
            resolved_type,
            prompt,
            _bg,
            task_id=task_id,
            workspace_path=workspace.path if workspace else None,
            branch=workspace.branch if workspace else None,
            owner_session_id=(state.get("session_id") or state.get("id")) if state else None,
            on_finished=on_finished,
        )
    except RuntimeError as exc:
        retained = ""
        if workspace:
            try:
                remove_isolated_worktree(cwd, workspace, state)
            except WorktreeAllocationError:
                record_workspace(state, task_id, workspace, cwd, status="cancelled")
                _log.exception("unable to clean up rejected background task workspace")
                retained = f" Retained workspace owner: {task_id}. " + _workspace_summary(workspace)
            else:
                record_workspace(state, task_id, workspace, cwd, status="released")
        return f"task: {exc}{retained}"

    registered = state is None
    try:
        if state is not None:
            registered = register_background_delivery(state, task.task_id, scope=turn_scope)
    finally:
        if not registered:
            cancel_task(task.task_id)
        registration_ready.set()
    if not registered:
        return "task: originating turn was superseded before subagent registration"
    hooks.emit_event(
        "subagent.task.spawned",
        hook_state,
        {
            "task_id": task.task_id,
            "requested_type": requested_type,
            "resolved_type": resolved_type,
            "profile": requested_type if profile else None,
        },
    )
    return json.dumps(
        {
            "spawned": True,
            "task_id": task.task_id,
            "status": task.status,
            "subagent_type": resolved_type,
            "requested_subagent_type": requested_type,
            "profile": requested_type if profile else None,
            "output_file": str(task.output_file),
            "workspace": {
                "path": workspace.path,
                "branch": workspace.branch,
            }
            if workspace
            else None,
            "hint": (
                "The task runs alongside this turn. Its status is delivered at model "
                "boundaries; AwaitShell returns on new activity or completion. A running "
                "receipt is not a final result. Paused work resumes "
                "only through an explicit continuation. Running work is cancelled "
                "when the turn ends."
            ),
        }
    )


def dispatch_await_task(
    args: dict[str, Any], state: dict[str, Any] | None = None, *, turn_ref=None,
) -> str:
    from tars.agentic.subagents.await_contract import registry_arguments

    try:
        args = registry_arguments(args)
    except ValueError as exc:
        return json.dumps({"ok": False, "error_code": "invalid_await_action", "error": str(exc)})
    task_id = (args.get("task_id") or "").strip()
    if not task_id:
        return "await_task: 'task_id' is required"
    if args.get("release_workspace") is True:
        from tars.agentic.subagents.background_delivery import delivery_receipt
        from tars.agentic.subagents.registry import await_task, get_task
        from tars.agentic.subagents.workspace_lifecycle import project_workspace_lifecycle, release_result
        from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

        if state is not None and turn_ref is not None and _turn_was_invalidated(state, turn_ref):
            return json.dumps({"ok": False, "error": "Originating turn ended; workspace retained."})
        output = release_result(task_id, state, turn_ref=turn_ref)
        if state is not None:
            parsed = json.loads(output)
            task = get_task(task_id)
            session_id = state.get("session_id") or state.get("id")
            owned = task is not None and (
                not (task.owner_session_id or session_id) or task.owner_session_id == session_id
            )
            if isinstance(parsed, dict) and parsed.get("ok") is True and owned:
                accepted = state.get("_accepted_background_receipts")
                prior = accepted.get(task_id) if isinstance(accepted, dict) else None
                if isinstance(prior, dict):
                    refreshed = await_task(task_id, block_until_ms=0, include_output=False)
                    project_workspace_lifecycle(state, refreshed)
                    candidate = delivery_receipt(refreshed)
                    if prior.get("status") == candidate.get("status"):
                        accepted[task_id] = candidate
        return output
    # Evidence inspection is read-only, even if a caller also supplies resume fields.
    exchange = args.get('evidence_exchange')
    continuation = args.get('continuation') if exchange is None else None
    from tars.agentic.subagents.registry import get_task

    task = get_task(task_id)
    session_id = (state.get("session_id") or state.get("id")) if state else None
    if task is not None and (task.owner_session_id or session_id) and (
        task.owner_session_id != session_id
    ):
        return json.dumps({"ok": False, "error": "task belongs to a different session"})
    if args.get("cancel") is True:
        from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated
        from tars.server.remote_tool_inbox import require_remote_tool_dispatch

        if state is None:
            return json.dumps({"ok": False, "error": "Cancellation requires an owning session."})
        if task is None:
            return json.dumps({"ok": False, "error": "Task runtime unavailable; cancellation unconfirmed."})
        require_remote_tool_dispatch(state)
        if turn_ref is not None and _turn_was_invalidated(state, turn_ref):
            return json.dumps({"ok": False, "error": "Originating turn ended; task unchanged."})
        cancel_task(task_id, owner_session_id=session_id)
        args["block_until_ms"] = 0
    if task is not None and continuation is not None and task.status != "paused":
        from tars.agentic.subagents.await_contract import task_actions

        return json.dumps({
            "ok": False, "task_id": task_id, **task_actions(task),
            "error_code": "invalid_resume_state", "error": "Only a paused task can be resumed.",
        })
    turn_scope = (
        (state.get("_current_turn_id"), state.get("_turn_token"))
        if state is not None and continuation is not None else None
    )
    if task is not None and state is not None and continuation is not None:
        if not register_background_delivery(state, task_id, scope=turn_scope):
            return json.dumps({"ok": False, "error": "continuation turn was superseded"})
    if exchange is not None and state is not None:
        saved = state.get('_background_exploration_evidence') or {}
        serialized = saved.get(task_id) if isinstance(saved, dict) else None
        if isinstance(serialized, str):
            from tars.agentic.subagents.receipt_projection import exploration_evidence_receipt

            return json.dumps(exploration_evidence_receipt(
                task_id, serialized, exchange=exchange,
                field=args.get('evidence_field', 'output'),
                start=args.get('evidence_start', 0),
                length=args.get('evidence_length', 12000),
            ), indent=2)
    block_until_ms = (
        int(args["block_until_ms"]) if args.get("block_until_ms") is not None else None
    )
    wait_scope = (
        (state.get("_current_turn_id"), state.get("_turn_token"))
        if state is not None else None
    )

    def check_wait() -> None:
        if state is None:
            return
        from tars.server.remote_tool_inbox import (
            RemoteToolWaitCancelledError,
            require_remote_tool_dispatch,
        )

        require_remote_tool_dispatch(state)
        if (state.get("_current_turn_id"), state.get("_turn_token")) != wait_scope:
            raise RemoteToolWaitCancelledError("Background wait superseded")

    receipt = registry_await_task(
        task_id, block_until_ms=block_until_ms, continuation=continuation,
        evidence_exchange=exchange,
        evidence_field=args.get('evidence_field', 'output'),
        evidence_start=args.get('evidence_start', 0),
        evidence_length=args.get('evidence_length', 12000),
        turn_scope=turn_scope,
        wait_guard=check_wait,
        after_progress_revision=(
            (state.get("_observed_background_progress_revision") or {}).get(task_id, 0)
            if state is not None and exchange is None else None
        ),
    )
    from tars.agentic.subagents.workspace_lifecycle import (
        project_workspace_lifecycle,
        record_workspace_completion,
    )

    if state is not None and task is not None:
        record_workspace_completion(state, task)
    project_workspace_lifecycle(state, receipt)
    if state is not None and exchange is None and receipt.get("ok") is True:
        from tars.agentic.subagents.background_delivery import delivery_receipt

        if isinstance(receipt.get("progress_revision"), int):
            state.setdefault("_observed_background_progress_revision", {})[task_id] = receipt[
                "progress_revision"
            ]
        state.setdefault("_accepted_background_receipts", {})[task_id] = delivery_receipt(receipt)
    if continuation is not None and receipt.get('error') == f'unknown task_id: {task_id}':
        return json.dumps({
            'ok': False, 'task_id': task_id,
            'error': (
                'Background task runtime unavailable; inspect its worktree before '
                're-delegating the remaining work.'
            ),
        }, indent=2)
    if (
        receipt.get('ok') is False
        and continuation is None
        and exchange is None
        and state is not None
    ):
        saved = state.get('_background_task_receipts')
        persisted = saved.get(task_id) if isinstance(saved, dict) else None
        if isinstance(persisted, dict) and persisted.get('task_id') == task_id:
            return json.dumps({
                **receipt, "task_id": task_id, "runtime_available": task is not None,
                "last_observed_receipt": persisted,
            }, indent=2)
    return json.dumps(receipt, indent=2)


__all__ = [
    "VALID_SUBAGENT_TYPES",
    "dispatch_await_task",
    "dispatch_task",
    "run_best_of_n",
    "run_general_subagent",
    "run_shell_subagent",
]
