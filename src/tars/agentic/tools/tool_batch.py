from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from tars.agentic.pull_requests.pr_review_execution import pr_review_tool_block
from tars.agentic.pull_requests.pr_usage_checkpoint import (
    bind_pending_pr_usage_call,
    confirm_pr_usage_snapshot,
)
from tars.agentic.pull_requests.pr_work_scope import pr_work_block
from tars.agentic.tools.remote_tool_bridge import (
    RemoteToolResultsDeadlineExceededError,
    _remote_tool_results_deadline_s,
    remote_tool_timeout_results,
)
from tars.agentic.tools.session_messages import SESSION_MESSAGE_TOOLS
from tars.agentic.tools.tool_batch_read_revision import (
    capture_mutation_paths,
)
from tars.agentic.tools.tool_batch_read_revision import (
    capture_read_revision as _capture_read_revision,
)
from tars.agentic.tools.tool_execution_status import (
    mark_server_nonexecuted,
    server_nonexecuted_result,
)
from tars.agentic.tools.tool_schema import _record_prehydrated_tool_pack_use
from tars.agentic.usage.execution_budget import _tool_can_mutate, plan_before_mutation_block
from tars.agentic.workspace.mutation_guards import (
    _REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX,
    _modularity_guard_edit_block,
    _remote_edit_args_with_modularity_guard_authorization,
    _remote_modularity_guard_edit_block,
)
from tars.agentic.workspace.mutation_receipts import acknowledged_file_mutation
from tars.runtime_context import turn_resources
from tars.server.remote_tool_inbox import (
    ensure_result_broker,
    remove_completed_pending_tool_calls,
    require_remote_tool_dispatch,
)

_log = logging.getLogger("tars.agentic")


def _execute_tool_batch_impl(
    batch: list[tuple[str, str, dict[str, Any]]],
    cwd: str,
    on_progress,
    state: dict[str, Any] | None = None,
    turn_ref: object | None = None,
) -> list[dict[str, Any]]:
    import tars.agentic.context.save_context_tools as _save_context_tools
    import tars.agentic.tools.remote_tool_bridge as _remote_tool_bridge
    import tars.agentic.tools.tool_dedup as _tool_dedup
    import tars.agentic.tools.tool_dispatch as _tool_dispatch
    import tars.agentic.tools.tool_misc as _tool_misc
    import tars.agentic.tools.tool_runtime as _tool_runtime
    import tars.agentic.workspace.file_safety as _file_safety
    import tars.agentic.workspace.tool_file_ops as _tool_file_ops
    if any(name == "NewPrDelivery" for _, name, _ in batch):
        from tars.agentic.pull_requests.tree_pr_delivery import execute_delivery_batch

        return execute_delivery_batch(batch, cwd, state)
    if any(name == "UpdateObjectiveTree" for _, name, _ in batch):
        from tars.agentic.objective.objective_tool import execute_objective_batch

        return execute_objective_batch(batch, cwd, on_progress, state)
    if batch and state is not None:
        from tars.agentic.objective.objective_admission import require_objective_execution

        require_objective_execution(
            state, tool_names=tuple(name for _, name, _ in batch), tool_calls=batch,
        )
        require_remote_tool_dispatch(state)
    tool_result_queue = state.get("_tool_result_queue") if state else None
    is_remote = tool_result_queue is not None
    remote_required = bool(state.get("_remote_execution_required")) if state else False

    if state is not None:
        if not (is_remote or remote_required):
            capture_mutation_paths(batch, cwd, state)
        for _, fn_name, fn_args in batch:
            if fn_name != "Read":
                continue
            path_arg = fn_args.get("path") or fn_args.get("file_path") or ""
            if not path_arg:
                continue
            resolved = str(Path(_file_safety._resolve_path(path_arg, cwd)).resolve())
            _tool_dedup._str_replace_streak_reset(state, resolved)

    if on_progress:
        for tc_id, fn_name, fn_args in batch:
            label = _tool_runtime._progress_label(fn_name, fn_args, cwd)
            on_progress(label)
            _log.info("tool call: name=%s label=%s call_id=%s", fn_name, label, tc_id)

    objectives = []
    executable = []
    deferred_awaits = []
    original_by_id = {tc_id: (name, args) for tc_id, name, args in batch}
    remote_write_success_overrides: dict[str, str] = {}
    from tars.agentic.context.project_context_tools import (
        observe_remote_project_context,
        project_context_write_state,
    )
    context_write_state = project_context_write_state(state or {})
    for tc_id, fn_name, fn_args in batch:
        block = (
            plan_before_mutation_block(state, fn_name, fn_args)
            or pr_work_block(state, fn_name, fn_args)
            or pr_review_tool_block(
                state, tc_id=tc_id, fn_name=fn_name, fn_args=fn_args, cwd=cwd
            )
            or _modularity_guard_edit_block( fn_name, fn_args, cwd, state)
        )
        if block:
            objectives.append(server_nonexecuted_result(state, tc_id, block))
            continue
        _record_prehydrated_tool_pack_use(state, fn_name)
        if fn_name == "TodoWrite" and state is not None:
            replace_arg = fn_args.get("replace")
            replace = True if replace_arg is None else bool(replace_arg)
            result = _tool_misc._exec_manage_tasks(fn_args.get("tasks", []), state, replace)
            objectives.append({"role": "tool", "tool_call_id": tc_id, "content": result})
        elif fn_name == "SaveRule" and (is_remote or remote_required):
            from tars.agentic.tools.guidance_publication import stage_rule_write

            merged, success_msg = _save_context_tools._build_remote_save_rule_write(
                fn_args["title"], fn_args["rule"], context_write_state, fn_args.get("supersedes"),
            )
            if merged is None:
                objectives.append(server_nonexecuted_result(state, tc_id, success_msg))
                continue
            stage_rule_write(state, tc_id, merged)
            remote_write_success_overrides[tc_id] = success_msg
            executable.append(
                (tc_id, "Write", {"path": ".tars/rules.md", "content": merged})
            )
        elif fn_name == "SaveProjectContext" and is_remote:
            merged, success_msg = _save_context_tools._build_remote_save_project_context_write(
                fn_args, cwd, context_write_state, call_id=tc_id,
            )
            if merged is None:
                objectives.append(server_nonexecuted_result(state, tc_id, success_msg))
                continue
            remote_write_success_overrides[tc_id] = success_msg
            executable.append(
                (tc_id, "Write", {"path": ".tars/context.json", "content": merged})
            )
        elif (is_remote or remote_required) and _tool_dedup._remote_read_should_execute_server_side(
            fn_name,
            fn_args,
            cwd,
        ):
            _capture_read_revision(tc_id, fn_name, fn_args, cwd, state)
            result = _tool_dispatch.execute_tool(
                fn_name, fn_args, cwd, state, call_id=tc_id, turn_ref=turn_ref,
            )
            objectives.append({"role": "tool", "tool_call_id": tc_id, "content": result})
        elif fn_name == "AwaitShell":
            deferred_awaits.append((tc_id, fn_name, fn_args))
        elif fn_name in {
            "Task",
            "explore",
            "SaveRule",
            "SaveProjectContext",
            "GetUsageStats",
            "SwitchMode",
            "RequestToolPack",
            "ReadSkill",
            "SelectPrWork",
            "ReadProjectContext",
            "GetObjectiveConstraint",
            "ListObjectiveWork",
            "ListInvocationEvidence",
            "VerifyObjectiveEvidence",
            "ManageEvidence",
            "PrReviewFixDelivery",
            "NewPrDelivery",
        }:
            result = _tool_dispatch.execute_tool(
                fn_name, fn_args, cwd, state, call_id=tc_id, turn_ref=turn_ref,
            )
            objectives.append({"role": "tool", "tool_call_id": tc_id, "content": result})
        elif fn_name in SESSION_MESSAGE_TOOLS:
            # These read other sessions' files; a bad one must fail the call, not this turn.
            objectives.append(_tool_runtime._execute_single_tool(
                tc_id, fn_name, fn_args, cwd, state, turn_ref=turn_ref,
            ))
        else:
            executable.append((tc_id, fn_name, fn_args))

    if remote_required and not is_remote and executable:
        tool_result_queue = ensure_result_broker(state)
        is_remote = True
        if on_progress:
            on_progress("Remote tool bridge reattached — waiting for IDE tool execution…")
        _log.warning(
            "remote tool execution required but broker was missing; recreated broker for tools=%s",
            sorted({fn for _, fn, _ in executable}),
        )

    results_map: dict[str, dict[str, Any]] = {}
    for obj in objectives:
        results_map[obj["tool_call_id"]] = obj

    if is_remote and executable:
        to_send: list[tuple[str, str, dict[str, Any]]] = []
        authorized_retries: dict[str, tuple[str, dict[str, Any]]] = {}
        from tars.execution_policy import policy_for_state
        from tars.server.remote_tool_identity import (
            authorize_uncertain_remote_retry,
            record_authorized_remote_retry,
            uncertain_remote_tool_calls,
        )

        # Configured-policy executors use the cwd on the exact lease descriptor.
        legacy_approval_cwd = (
            {"_execution_cwd": cwd}
            if state.get("_executing_approved_pending_batch") and not policy_for_state(state).configured
            else {}
        )
        for tc_id, fn_name, fn_args in executable:
            original_name, original_args = original_by_id[tc_id]
            uncertain_call_ids = (
                uncertain_remote_tool_calls(state, original_name, original_args)
                if _tool_can_mutate(fn_name, fn_args) else []
            )
            if uncertain_call_ids and not authorize_uncertain_remote_retry(
                state, original_name, original_args,
            ):
                results_map[tc_id] = server_nonexecuted_result(
                    state, tc_id,
                    (
                        "BLOCKED: Prior remote call(s) "
                        f"{', '.join(uncertain_call_ids)} may have executed. Repeating "
                        "this operation requires the user's approval of this exact call; "
                        "tell the user it may duplicate effects."
                    ),
                )
                continue
            modularity_block = _modularity_guard_edit_block(
                 fn_name, fn_args, cwd, state
            )
            blocked_streak = (
                modularity_block
                or _tool_dedup._check_str_replace_failure_loop(tc_id, fn_name, fn_args, cwd, state)
                or _tool_dedup._check_str_replace_streak(tc_id, fn_name, fn_args, cwd, state)
            )
            if blocked_streak:
                results_map[tc_id] = mark_server_nonexecuted(state, blocked_streak)
                continue
            if fn_name == "Shell":
                bind_pending_pr_usage_call(state, tc_id, str(fn_args.get("command") or ""))
            grep_as_read = _tool_dedup._check_grep_as_read(tc_id, fn_name, fn_args, cwd, state)
            if grep_as_read:
                results_map[tc_id] = grep_as_read
                continue
            _tool_dedup._invalidate_remote_write_reads(fn_name, fn_args, cwd, state)
            blocked_search = _tool_dedup._check_dedup_search(fn_name, fn_args, state, tc_id)
            if blocked_search:
                results_map[tc_id] = blocked_search
                continue
            to_send.append((tc_id, fn_name, fn_args))
            if uncertain_call_ids:
                authorized_retries[tc_id] = (original_name, original_args)

        if to_send:
            from tars.agentic.tools.remote_tool_recovery import checkpoint_local_siblings

            checkpoint_local_siblings(state, batch, list(results_map.values()))
            model_calls = [(tc_id, *original_by_id[tc_id]) for tc_id, _, _ in to_send]
            # The client may execute reads before mutations while returning results
            # in request order. Capture the revision before dispatch so later
            # mutation handling cannot make pre-mutation read content look current.
            for tc_id, fn_name, fn_args in to_send:
                _capture_read_revision(tc_id, fn_name, fn_args, cwd, state)
            _log.info(
                "remote tool execution: sending %d of %d tool(s) to client",
                len(to_send),
                len(executable),
            )
            outbound_to_send = [
                (
                    tc_id,
                    fn_name,
                    _remote_edit_args_with_modularity_guard_authorization(
                         fn_name, fn_args, cwd, state
                    ),
                )
                for tc_id, fn_name, fn_args in to_send
            ]
            batch_payload = [
                {"call_id": tc_id, "name": fn_name, "args": {**fn_args, **legacy_approval_cwd}}
                for tc_id, fn_name, fn_args in outbound_to_send
            ]
            from tars.server.remote_tool_inbox import record_outbox_dispatch

            deadline_s = _remote_tool_results_deadline_s(to_send, state=state)
            dispatch_started = time.monotonic()
            record_outbox_dispatch(
                state,
                batch_payload,
                turn_id=state.get("_current_turn_id")
                if isinstance(state.get("_current_turn_id"), int)
                else None,
                deadline_s=deadline_s,
                original_name_by_call_id={
                    tc_id: name for tc_id, name, _ in model_calls
                },
                original_args_by_call_id={
                    tc_id: args for tc_id, _, args in model_calls
                },
            )
            for retry_call_id, (retry_name, retry_args) in authorized_retries.items():
                record_authorized_remote_retry(state, retry_name, retry_args, retry_call_id)
            journal_elapsed_ms = (time.monotonic() - dispatch_started) * 1000
            signal_started = time.monotonic()
            signal_sse = turn_resources(state).signal_sse
            if signal_sse:
                signal_sse()
            signal_elapsed_ms = (time.monotonic() - signal_started) * 1000
            checkpoint_started = time.monotonic()
            # Persist the pending batch before blocking on the queue.
            checkpoint = state.get("_session_checkpoint")
            if callable(checkpoint):
                checkpoint()
            checkpoint_elapsed_ms = (time.monotonic() - checkpoint_started) * 1000
            _log.info(
                "remote tool dispatch timing: journal_ms=%.1f signal_ms=%.1f checkpoint_ms=%.1f",
                journal_elapsed_ms,
                signal_elapsed_ms,
                checkpoint_elapsed_ms,
            )
            wait_started = time.monotonic()
            try:
                remote_results = _remote_tool_bridge._wait_remote_tool_results(
                    tool_result_queue,
                    state,
                    turn_ref,
                    deadline_s=deadline_s,
                    expected_call_ids=[tc_id for tc_id, _, _ in to_send],
                )
            except RemoteToolResultsDeadlineExceededError as exc:
                if exc.classification in {"no_execution_receipt", "preflight_failed"}:
                    raise
                remote_results = remote_tool_timeout_results(state, to_send, exc)
                if not remote_results:
                    raise
                remove_completed_pending_tool_calls(state, remote_results)
                _log.warning(
                    "remote tool deadline converted to model-visible results: call_ids=%s",
                    [result["tool_call_id"] for result in remote_results],
                )
            wait_elapsed_ms = (time.monotonic() - wait_started) * 1000
            dispatched_at = state.get("_tool_outbox_dispatched_at")
            first_result_at = state.get("_tool_outbox_first_result_at")
            first_result_elapsed_ms = (
                (first_result_at - dispatched_at) * 1000
                if isinstance(dispatched_at, (int, float))
                and isinstance(first_result_at, (int, float))
                else None
            )
            _log.info(
                "remote tool result timing: first_result_ms=%s completion_wait_ms=%.1f expected=%d",
                (
                    f"{first_result_elapsed_ms:.1f}"
                    if first_result_elapsed_ms is not None
                    else "unavailable"
                ),
                wait_elapsed_ms,
                len(to_send),
            )
            tool_name_by_id = {tc_id: fn_name for tc_id, fn_name, _ in to_send}
            tool_args_by_id = {tc_id: fn_args for tc_id, _, fn_args in to_send}
            remote_modularity_blocks: dict[str, str | None] = {}
            retry_to_original: dict[str, str] = {}
            retry_payload: list[dict[str, Any]] = []
            for r in remote_results:
                tc_id = r["tool_call_id"]
                fn = tool_name_by_id.get(tc_id, "")
                remote_modularity_block = _remote_modularity_guard_edit_block(
                     fn, tool_args_by_id.get(tc_id, {}), r["content"], cwd, state
                )
                remote_modularity_blocks[tc_id] = remote_modularity_block
                if (
                    r["content"].startswith(_REMOTE_MODULARITY_GUARD_REQUIRED_PREFIX)
                    and remote_modularity_block is None
                ):
                    # The IDE caches completed results by call id, so retain the mutation
                    # but give its authorized retry a distinct delivery identity.
                    retry_tc_id = f"{tc_id}:modularity-guard-retry"
                    retry_to_original[retry_tc_id] = tc_id
                    retry_payload.append(
                        {
                            "call_id": retry_tc_id,
                            "name": fn,
                            "args": {
                                **_remote_edit_args_with_modularity_guard_authorization(
                                    fn, tool_args_by_id.get(tc_id, {}), cwd, state,
                                ),
                                **legacy_approval_cwd,
                            },
                        }
                    )
            def _finalize_remote_results(results_batch, receipts_by_id):
                from tars.agentic.objective.objective_result_fence import promote_results

                effective = [
                    {
                        **r,
                        "content": receipts_by_id[r["tool_call_id"]]["content"],
                        **{
                            key: receipts_by_id[r["tool_call_id"]][key]
                            for key in ("is_error", "execution_status", "shell_execution", "objective_stale")
                            if key in receipts_by_id[r["tool_call_id"]]
                        },
                    }
                    if r["tool_call_id"] in receipts_by_id else r
                    for r in results_batch
                ]
                subset_ids = {r["tool_call_id"] for r in effective}
                subset_calls = [call for call in model_calls if call[0] in subset_ids]
                promote_results(state, subset_calls, effective)
                for r in effective:
                    tc_id = r["tool_call_id"]
                    content = r["content"]
                    fn = tool_name_by_id.get(tc_id, "")
                    if r.get("objective_stale"):
                        results_map[tc_id] = {
                            **r, "role": "tool", "tool_call_id": tc_id, "content": content,
                            "mutation_acknowledged": False,
                        }
                        continue
                    if fn == "GetPullRequestSnapshot":
                        confirm_pr_usage_snapshot(state, tool_args_by_id[tc_id].get("pr"), content)
                    if fn == "Shell":
                        from tars.agentic.tools.remote_shell_result import prepare_remote_shell_result

                        content = prepare_remote_shell_result(
                            state, tc_id, tool_args_by_id.get(tc_id, {}), r, cwd,
                        )
                    remote_modularity_block = remote_modularity_blocks.get(tc_id)
                    if remote_modularity_block:
                        content = remote_modularity_block
                    mutation_acknowledged = (
                        not r.get("is_error")
                        and acknowledged_file_mutation(fn, str(content or ""))
                    )
                    override = remote_write_success_overrides.get(tc_id)
                    if override is not None and mutation_acknowledged:
                        content = override
                    else:
                        content = _tool_runtime._truncate_tool_result_for_model(
                            content, fn, tc_id=tc_id, cwd=cwd, state=state
                        )
                    if fn == "Read":
                        content = _file_safety._modularity_guard_postprocess_remote_read(
                            content, tool_args_by_id.get(tc_id, {}), cwd, state
                        )
                    elif (
                        fn in {"MultiFileBulkStrReplace", "Write", "Delete"}
                        and mutation_acknowledged
                    ):
                        mutation_args = tool_args_by_id.get(tc_id, {})
                        path_args = (
                            [
                                file.get("path") or file.get("file_path")
                                for file in mutation_args.get("files", [])
                                if isinstance(file, dict)
                                and (file.get("path") or file.get("file_path"))
                            ]
                            if fn == "MultiFileBulkStrReplace"
                            else [mutation_args.get("path") or mutation_args.get("file_path")]
                        )
                        for path_arg in path_args:
                            if not path_arg:
                                continue
                            resolved = str(Path(_file_safety._resolve_path(path_arg, cwd)).resolve())
                            _tool_file_ops._invalidate_read_cache(resolved, state, revision_changed=True)
                    results_map[tc_id] = {
                        **r, "role": "tool", "tool_call_id": tc_id, "content": content,
                        "mutation_acknowledged": mutation_acknowledged,
                    }
                    observe_remote_project_context(
                        state, fn, tool_args_by_id[tc_id], results_map[tc_id], cwd,
                    )
                    _tool_dedup._record_remote_read_result(
                        fn,
                        tool_args_by_id.get(tc_id, {}),
                        content,
                        cwd,
                        state,
                    )

            retry_receipts: dict[str, dict[str, Any]] = {}
            retry_originals = set(retry_to_original.values())
            if retry_payload:
                from tars.agentic.tools.remote_tool_recovery import checkpoint_local_siblings
                from tars.server.remote_tool_inbox import record_outbox_dispatch

                non_retry = [r for r in remote_results if r["tool_call_id"] not in retry_originals]
                if non_retry:
                    _finalize_remote_results(non_retry, {})
                    checkpoint_local_siblings(
                        state, batch, [results_map[r["tool_call_id"]] for r in non_retry],
                    )
                record_outbox_dispatch(
                    state,
                    retry_payload,
                    turn_id=state.get("_current_turn_id")
                    if isinstance(state.get("_current_turn_id"), int)
                    else None,
                    deadline_s=deadline_s,
                    original_name_by_call_id={
                        retry_id: original_by_id[original_id][0]
                        for retry_id, original_id in retry_to_original.items()
                    },
                    original_args_by_call_id={
                        retry_id: original_by_id[original_id][1]
                        for retry_id, original_id in retry_to_original.items()
                    },
                )
                signal_sse = turn_resources(state).signal_sse
                if signal_sse:
                    signal_sse()
                checkpoint = state.get("_session_checkpoint")
                if callable(checkpoint):
                    checkpoint()
                try:
                    retry_results = _remote_tool_bridge._wait_remote_tool_results(
                        tool_result_queue,
                        state,
                        turn_ref,
                        deadline_s=deadline_s,
                        expected_call_ids=list(retry_to_original),
                    )
                except RemoteToolResultsDeadlineExceededError as exc:
                    if exc.classification in {"no_execution_receipt", "preflight_failed"}:
                        raise
                    retry_results = remote_tool_timeout_results(
                        state,
                        [
                            (call["call_id"], call["name"], call["args"])
                            for call in retry_payload
                        ],
                        exc,
                    )
                    if not retry_results:
                        raise
                    remove_completed_pending_tool_calls(state, retry_results)
                retry_receipts = {
                    retry_to_original[result["tool_call_id"]]: result
                    for result in retry_results
                    if result["tool_call_id"] in retry_to_original
                }
                _finalize_remote_results(
                    [r for r in remote_results if r["tool_call_id"] in retry_originals],
                    retry_receipts,
                )
            else:
                _finalize_remote_results(remote_results, {})

        for tc_id, fn_name, fn_args in executable:
            if tc_id not in results_map:
                missing_ids = [call_id for call_id, _, _ in executable
                               if call_id not in results_map]
                raise RuntimeError(
                    "remote tool execution returned incomplete results: "
                    f"missing tool_call_id(s) {missing_ids} from client POST /api/tool-results"
                )
        for tc_id, fn_name, fn_args in deferred_awaits:
            result = _tool_dispatch.execute_tool(
                fn_name, fn_args, cwd, state, call_id=tc_id, turn_ref=turn_ref,
            )
            results_map[tc_id] = {"role": "tool", "tool_call_id": tc_id, "content": result}
        return [results_map[tc_id] for tc_id, _, _ in batch]

    from tars.agentic.tools.tool_batch_local import execute_local_batch

    local_results = execute_local_batch(
        [item for item in batch if item not in deferred_awaits],
        executable, results_map,  cwd, state, _capture_read_revision, turn_ref,
    )
    results_map.update({result["tool_call_id"]: result for result in local_results})
    for tc_id, fn_name, fn_args in deferred_awaits:
        result = _tool_dispatch.execute_tool(
            fn_name, fn_args, cwd, state, call_id=tc_id, turn_ref=turn_ref,
        )
        results_map[tc_id] = {"role": "tool", "tool_call_id": tc_id, "content": result}
    return [results_map[tc_id] for tc_id, _, _ in batch]
