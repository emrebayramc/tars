from __future__ import annotations

from tars.runtime_context import turn_resources, turn_scratch

# ruff: noqa: E501,I001,N806
import logging
import os
import queue
import time
from typing import Any

from tars.agentic.turn.approval_batch_execution import (
    PendingApprovalStaleError, discard_pending_tool_batch, execute_pending_tool_batch, pending_batch_ready,
)
from tars.agentic.objective.conversation_transition import transition_is_continuation
from tars.agentic.evidence.invocation_evidence import prepare_correction_invocation_evidence
from tars.agentic.model.session_model import session_model_for_state
from tars.agentic.model.session_model import session_effort
from tars.agentic.tools.remote_tool_recovery import last_recorded_iteration
from tars.agentic.turn.turn_loop_instructions import build_iteration_instructions, build_turn_instructions
from tars.agentic.objective.objective_result_fence import fenced_call_llm as _call_llm_with_retries

from tars.agentic.turn.turn_loop_events import make_turn_event_emitter, make_turn_finisher
from tars.agentic.turn.turn_loop_prelude import (
    log_turn_start,
    note_finished_tasks,
    prepare_turn_start_state,
    reset_stale_in_progress_tasks,
)
from tars.agentic.turn.turn_question import question_pause_text
from tars.agentic.terminal.terminal_repair_tools import cache_preserving_tools, read_repair_tools
from tars.agentic.turn.turn_commentary import commentary_count
from tars.agentic.turn.turn_response_commentary import extract_turn_response
from tars.agentic.turn.turn_terminal_phase import (
    review_batch_for_response, review_snapshot_validation_tools, should_enter_terminal_phase,
    should_process_terminal_response, terminal_phase_input,
)
from tars.agentic.turn.turn_loop_terminal import (
    process_model_terminal,
    format_runtime_terminal,
)
from tars.turn_steering import (
    STEERING_PENDING, claim_terminal_steering, refresh_steering_input, steering_pending,
)

_log = logging.getLogger("tars.agentic")


def run_agentic_turn(
    state: dict[str, Any],
    user_text: str,
    event_queue: queue.Queue | None = None,
    *,
    expected_turn_token: str | None = None,
) -> None:
    import tars.agentic.evidence.action_log as _action_log
    import tars.agentic.model.active_model_state as _active_model_state
    import tars.agentic.context.context_pressure as _context_pressure
    import tars.agentic.context.context_telemetry as _context_telemetry
    import tars.agentic.objective.correction_state as _correction_state
    import tars.agentic.context.iteration_input as _iteration_input
    import tars.agentic.turn.mode_gate as _mode_gate
    import tars.agentic.model.model_routing as _model_routing
    import tars.agentic.objective.objective_result_fence as _objective_result_fence
    import tars.agentic.objective.objective_step_admission as _objective_steps
    import tars.agentic.tools.remote_tool_bridge as _remote_tool_bridge
    import tars.agentic.context.response_chaining as _response_chaining
    import tars.agentic.turn.run_loop_helpers as _run_loop_helpers
    import tars.agentic.tools.tool_batch_entry as _tool_batch_entry
    import tars.agentic.tools.tool_misc as _tool_misc
    import tars.agentic.tools.tool_runtime as _tool_runtime
    import tars.agentic.tools.tool_schema as _tool_schema
    import tars.agentic.model.tpm_route as _tpm_route
    import tars.agentic.turn.turn_state as _turn_state
    turn_ref = expected_turn_token if expected_turn_token is not None else state.get("_turn_token")
    if expected_turn_token is not None and _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
        return
    cwd = state.get("working_dir") or os.getcwd()
    on_progress = turn_resources(state).on_progress
    action_log: list[str] = []
    state["_reads_this_turn"], state["_read_revisions_this_turn"], state["_read_results_this_turn"] = {}, {}, {}
    chain_mode = _response_chaining.response_chaining_mode()
    _response_chaining.reset_response_chain_candidate(
        state,
        reason=_response_chaining.ChainResetReason.TURN_START,
        mode=chain_mode,
    )
    if not state.get("_restart_resume_mode"):
        _response_chaining.reset_turn_chain_telemetry(state)
    # Restart-resume mode preserves the partial chain + evidence so the
    # main loop continues from where the killed worker left off rather
    # than wiping back to zero. Set by `tars.agentic.turn.restart_resume.
    # resume_after_remote_tool_dispatch` after recording the late tool
    # result. The flag is popped here so it can't leak into the next
    # turn (cleared in restart_resume's finally too, but doubled-up
    # for safety).
    restart_resume_mode = bool(state.pop("_restart_resume_mode", False))
    if not restart_resume_mode:
        state["_evidence_path_revisions"], state["_revision_replay_cache_hits"], state["_revision_replay_cache_misses"], state["_revision_replay_invalidations"] = {}, 0, 0, 0
        _turn_state.clear_ephemeral_turn_context(state)
    pending = state.get("pending_tool")
    if isinstance(pending, dict) and not pending_batch_ready(state, pending):
        discard_pending_tool_batch(state)
    if not restart_resume_mode:
        _tool_schema._prehydrate_continuation_tool_packs(state, user_text)
        prepare_correction_invocation_evidence(state)
        inherited = _turn_state._inherit_interrupted_prior_turn_chain(state, user_text)
        state["_turn_evidence_rounds"] = []
        state["_turn_function_chain"] = list(inherited)
        if inherited:
            state["_inherited_interrupted_chain"] = True
            _turn_state._rebuild_read_dedup_from_inherited_chain(state, inherited, cwd)
        else:
            state.pop("_inherited_interrupted_chain", None)
        state["_tool_touched_paths"] = []
        if inherited:
            _log.info(
                "agentic: inherited %d tool chain entries from prior unfinished turn",
                len(inherited),
            )
    else:
        state.setdefault("_turn_evidence_rounds", [])
        state.setdefault("_turn_function_chain", [])
        state.setdefault("_tool_touched_paths", [])
        state.pop("_inherited_interrupted_chain", None)
        turn_scratch(state).pop("_inherited_tool_evidence_source_turn_id", None)
        _response_chaining.mark_restarted_turn_chain_telemetry(state)
        _response_chaining.reset_response_chain_candidate(
            state,
            reason=_response_chaining.ChainResetReason.RESTART_RESUME,
            mode=chain_mode,
        )
    from tars.agentic.objective.objective_admission import require_objective_control

    require_objective_control(state)
    state["_turn_stream_timeouts"] = 0
    state.pop("_stream_timeout_replay_budget", None)
    state.pop("_context_pressure_replay_budget", None)
    _context_telemetry.reset_context_inspector(state)
    _active_model_state.clear_active_model_state(state)

    prepare_turn_start_state(
        state=state,
        user_text=user_text,
        sync_complex_plan_gate=_mode_gate._sync_complex_plan_gate,
        seed_objective_for_turn=_correction_state.seed_objective_for_turn,
        reset_task_list_for_new_objective=_correction_state.reset_task_list_for_new_objective,
        log=_log,
    )

    _turn_start = time.monotonic()
    sid = state.get("session_id") or state.get("id") or "?"
    log_turn_start(state, user_text, cwd, str(sid), _log)

    if not restart_resume_mode:
        note_finished_tasks(state)
    reset_stale_in_progress_tasks(state, _log)

    streaming_text: list[str] = state.setdefault("_streaming_text", [])
    reasoning_chunks: list[str] = state.setdefault("_reasoning_stream_chunks", [])

    if on_progress:
        on_progress("Running agentic turn (LLM + tools)…")

    emit = make_turn_event_emitter(
        state=state,
        on_progress=on_progress,
        streaming_text=streaming_text,
        reasoning_chunks=reasoning_chunks,
        event_queue=event_queue,
    )
    from tars.agentic.turn.wait_steering import install_wait_responder
    install_wait_responder(state, emit)

    finish = make_turn_finisher(
        state, action_log, emit, turn_ref,
        _action_log._compress_action_log, _remote_tool_bridge._turn_was_invalidated,
    )

    policy = state.get("_cost_policy")
    if isinstance(policy, dict):
        policy["warnings_emitted"] = []
    instructions, instruction_segments = build_turn_instructions(state, user_text)

    pending = state.get("pending_tool")

    resumed_batch: tuple[list[Any], list[dict[str, Any]], bool] | None = None
    if isinstance(pending, dict) and pending_batch_ready(state, pending):
        _log.info("resuming pending batch: %s", pending.get("name"))
        try:
            resumed_batch = execute_pending_tool_batch(
                state=state,
                pending=pending,
                cwd=cwd,
                on_progress=on_progress,
                turn_ref=turn_ref,
                execute_tool_batch=_tool_batch_entry.execute_tool_batch,
                turn_was_invalidated=_remote_tool_bridge._turn_was_invalidated,
            )
        except PendingApprovalStaleError as error:
            if finish(str(error), event_type="blocked"):
                return
        except _remote_tool_bridge.TurnSuperseded:
            _log.info("agentic: turn superseded during remote tool wait (resume batch), stopping")
            return
        else:
            if resumed_batch is None:
                return
            batch, tool_results, _approved = resumed_batch
    if resumed_batch is not None:
        action_log.append(_action_log._tool_action_summary(batch, tool_results, cwd))
        _objective_result_fence.record_tool_evidence_and_checkpoint(
            state, iteration=0, batch=batch, tool_results=tool_results,
            user_text=user_text,
        )
        if on_progress:
            on_progress("Thinking — model step…")

    input_items = _iteration_input._build_iteration_input(state, user_text)
    input_items = _turn_state._apply_replay_pressure_budget_if_needed(
        state, instructions=instructions, input_items=input_items, user_text=user_text,
    )
    if resumed_batch is not None:
        turn_scratch(state)["_agentic_last_tool_batch"] = list(batch)
    else:
        turn_scratch(state).pop("_agentic_last_tool_batch", None)

    initial_tools_for_turn = _tool_schema._tools_for_state(state)
    input_items = _context_pressure._maybe_summarize_under_context_cap(
        state,
        instructions=instructions,
        input_items=input_items,
        tools=initial_tools_for_turn,
        user_text=user_text,
    )
    ctx_chars_0 = _tpm_route.agentic_context_total_chars(instructions, input_items, tools=initial_tools_for_turn)
    pinned_model = session_model_for_state(state)
    base_model = pinned_model or _model_routing._classify_task_model(user_text, state)
    model = (
        pinned_model
        or _context_pressure._ensure_model_context_capacity(_tpm_route.tpm_route_model(base_model, ctx_chars_0), ctx_chars_0)
    )
    consecutive_timeouts = int(state.get("_consecutive_turn_timeouts") or 0)
    if not pinned_model and consecutive_timeouts >= 2 and transition_is_continuation(state, user_text):
        fallback = _model_routing._model_light()
        if fallback != model:
            _log.warning(
                "consecutive_turn_timeouts=%d — downgrading model %s -> %s for continuation retry",
                consecutive_timeouts, model, fallback,
            )
            model = _context_pressure._ensure_model_context_capacity(fallback, ctx_chars_0)
    if not pinned_model:
        model = _context_pressure._apply_cost_model_policy(state, model, total_chars=ctx_chars_0)
    _log.info("task model selected: %s (context_chars=%d)", model, ctx_chars_0)
    if model != base_model:
        _log.info("tpm_route: model switch %s -> %s (threshold env TARS_TPM_ROUTE_MODEL_*)", base_model, model)
    state["_agentic_model"] = model
    iteration = last_recorded_iteration(state) if restart_resume_mode else 0
    _active_model_state.update_active_model_state(state, model=model, iteration=iteration + 1)

    terminal_only = False
    turn_tools: list[dict[str, Any]] | None = None
    while True:
        iteration += 1
        if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
            _log.info("agentic: turn invalidated at iteration %d, stopping", iteration)
            return
        iteration_instructions, instruction_segments = build_iteration_instructions(state, instruction_segments)
        streaming_text.clear()
        reasoning_chunks.clear()
        tools_for_turn = [] if terminal_only else read_repair_tools(state, _tool_schema._tools_for_state(state))
        input_items = _context_pressure._maybe_summarize_under_context_cap(
            state,
            instructions=iteration_instructions,
            input_items=input_items,
            tools=tools_for_turn,
            user_text=user_text,
        )
        bd_ctx = _context_telemetry.breakdown_agentic_input(iteration_instructions, input_items, tools=tools_for_turn)
        effort_raw = session_effort(state)
        desired_model = (
            model
            if pinned_model
            else _context_pressure._ensure_model_context_capacity(
                _tpm_route.tpm_route_model(base_model, bd_ctx["total_chars"]),
                bd_ctx["total_chars"],
            )
        )
        if not pinned_model:
            desired_model = _context_pressure._apply_cost_model_policy(
                state, desired_model, total_chars=bd_ctx["total_chars"]
            )
        if desired_model != model:
            _log.info(
                "agentic model %s -> %s (effort_raw=%s context_chars=%d iter=%d)",
                model,
                desired_model,
                effort_raw,
                bd_ctx["total_chars"],
                iteration,
            )
            model = desired_model
            state["_agentic_model"] = model
        # The cap is for the default; an effort the user chose stays.
        effort = effort_raw if state.get("_session_effort") else (
            _tpm_route.tpm_cap_reasoning_effort(effort_raw, bd_ctx["total_chars"])
        )
        if effort != effort_raw:
            _log.info(
                "agentic effort %s -> %s (context_chars=%d iter=%d)",
                effort_raw,
                effort,
                bd_ctx["total_chars"],
                iteration,
            )
        _active_model_state.update_active_model_state(
            state, model=model, iteration=iteration, reasoning_effort=effort
        )

        _log.info(
            "agentic loop iteration %d, model=%s, input_len=%d, effort=%s, context_chars=%d",
            iteration, model, len(input_items), effort, bd_ctx["total_chars"],
        )

        emit({"type": "iteration", "n": iteration})
        first_commentary_message = commentary_count(state)

        request_tools, tool_choice = cache_preserving_tools(model, tools_for_turn, turn_tools)
        if tool_choice is None:
            turn_tools = tools_for_turn
        resp = _call_llm_with_retries(
            state,
            iteration=iteration,
            model=model,
            effort=effort,
            instructions=iteration_instructions,
            input_items=input_items,
            tools_for_turn=tools_for_turn,
            request_tools=request_tools,
            tool_choice=tool_choice,
            user_text=user_text,
            sid=str(sid),
            chain_mode=chain_mode,
            route_context_chars=bd_ctx["total_chars"],
            instruction_segments=instruction_segments.telemetry_segments(),
            emit=emit,
        )
        if resp is None:
            terminal_only = False
            turn_scratch(state).pop("_terminal_only_answer", None)
            if not _remote_tool_bridge._turn_was_invalidated(state, turn_ref) and not claim_terminal_steering(
                state, model_failed=True,
            ):
                input_items = refresh_steering_input(state, user_text)
                continue
            return
        if resp is STEERING_PENDING or steering_pending(state):
            terminal_only = False
            turn_scratch(state).pop("_terminal_only_answer", None)
            input_items = refresh_steering_input(state, user_text)
            continue
        resp_output = resp.output

        if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
            return

        function_calls, content = extract_turn_response(
            state, resp_output, model, iteration, emit, first_commentary_message,
        )
        _response_chaining.record_response_chain_candidate(
            state,
            response_id=getattr(resp, "id", None),
            turn_id=state.get("_current_turn_id") if isinstance(state.get("_current_turn_id"), int) else None,
            iteration=iteration,
            model=model,
            output_tokens=getattr(getattr(resp, "usage", None), "output_tokens", 0) or 0,
            tool_call_ids=[
                str(
                    getattr(fc, "call_id", None)
                    or getattr(fc, "id", None)
                    or (fc.get("call_id") if isinstance(fc, dict) else "")
                    or (fc.get("id") if isinstance(fc, dict) else "")
                )
                for fc in function_calls
            ],
            mode=chain_mode,
        )

        reasoning_text = _run_loop_helpers.extract_reasoning_text(resp_output)
        if reasoning_text and not reasoning_chunks:
            reasoning_chunks.append(reasoning_text)
            signal_fn = turn_resources(state).signal_sse
            if signal_fn:
                signal_fn()
        review_batch = review_batch_for_response(state, model, resp_output, content, terminal_only)
        if should_enter_terminal_phase(
            model, terminal_only, function_calls, content, resp, review_batch, state,
        ):
            input_items = terminal_phase_input(state, user_text, content, chain_mode)
            terminal_only = True
            continue
        if should_process_terminal_response(state, model, resp_output, function_calls, review_batch, terminal_only):
            if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
                return
            turn_scratch(state).pop("_terminal_only_answer", None)
            working_input = process_model_terminal(
                content, state, emit, finish, _run_loop_helpers.format_terminal_response,
                _context_pressure._consume_cost_policy_warnings, sid, iteration, _turn_start,
                response_output=resp_output, response_id=getattr(resp, "id", None),
                response_status=getattr(resp, "status", None),
                model=model,
            )
            if working_input is not None:
                terminal_only = False
                input_items = working_input
                continue
            return

        batch = review_batch or _tool_runtime._parse_response_tool_calls(function_calls)
        if review_batch:
            _response_chaining.reset_response_chain_candidate(
                state, reason=_response_chaining.ChainResetReason.SERVER_REVIEW_SNAPSHOT, mode=chain_mode,
            )
        from tars.agentic.tools.tool_argument_admission import (
            prepare_model_tool_batch,
            split_invalid_read_batch,
        )
        from tars.agentic.turn.turn_tool_input import next_tool_input

        # A malformed call among file reads costs only that call, not the batch.
        model_batch, rejected_results = batch, []
        split = None if review_batch else split_invalid_read_batch(
            state, batch, tools_for_turn, cwd)
        if split is not None:
            rejected_calls, rejected_results, batch = split
            _objective_result_fence.record_tool_evidence_and_checkpoint(
                state, iteration=iteration, batch=rejected_calls,
                tool_results=rejected_results, user_text=user_text,
            )
        evidence_block_results = prepare_model_tool_batch(
            state, batch, review_snapshot_validation_tools(tools_for_turn)
            if review_batch else tools_for_turn,
        )
        if evidence_block_results is not None and rejected_results:
            _objective_result_fence.record_tool_evidence_and_checkpoint(
                state, iteration=iteration, batch=batch,
                tool_results=evidence_block_results, user_text=user_text,
            )
            batch, evidence_block_results = model_batch, [*rejected_results, *evidence_block_results]
            by_id = {result["tool_call_id"]: result for result in evidence_block_results}
            evidence_block_results = [by_id[call_id] for call_id, _, _ in batch]
            input_items = next_tool_input(
                state, batch, evidence_block_results, user_text=user_text,
                model=model, instructions=instructions, chain_mode=chain_mode,
                force_replay=True,
            )
            turn_scratch(state)["_agentic_last_tool_batch"] = list(batch)
            continue
        if evidence_block_results is not None:
            action_log.append(_action_log._tool_action_summary(batch, evidence_block_results, cwd))
            _objective_result_fence.record_tool_evidence_and_checkpoint(
                state, iteration=iteration, batch=batch, tool_results=evidence_block_results,
                user_text=user_text,
            )
            if on_progress:
                on_progress("Thinking — model step…")
            input_items = next_tool_input(
                state, batch, evidence_block_results, user_text=user_text,
                model=model, instructions=instructions, chain_mode=chain_mode,
                force_replay=not all(result.get("argument_validation_failed")
                                     for result in evidence_block_results),
            )
            turn_scratch(state)["_agentic_last_tool_batch"] = list(batch)
            continue

        from tars.agentic.objective.objective_batch import prepare_objective_phase

        request_batch = model_batch
        try:
            planning = prepare_objective_phase(batch, cwd, on_progress, state, turn_ref)
        except _remote_tool_bridge.TurnSuperseded:
            return
        if planning is not None:
            planned_batch, planning_results, batch = planning
            action_log.append(_action_log._tool_action_summary(planned_batch, planning_results, cwd))
            _objective_result_fence.record_tool_evidence_and_checkpoint(
                state, iteration=iteration, batch=planned_batch,
                tool_results=planning_results, user_text=user_text,
            )
            if not batch:
                input_items = next_tool_input(
                    state, planned_batch, planning_results, user_text=user_text,
                    model=model, instructions=instructions, chain_mode=chain_mode,
                )
                turn_scratch(state)["_agentic_last_tool_batch"] = list(planned_batch)
                continue
        from tars.agentic.turn.turn_tool_approval import publish_tool_approval, select_tool_approval
        from tars.execution_policy import admission, policy_for_state

        approval_batch, unsafe_idx, approval_block = select_tool_approval(state, batch, cwd)
        if unsafe_idx is not None:
            if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
                return
            if not claim_terminal_steering(state):
                input_items = refresh_steering_input(state, user_text)
                continue
            publish_tool_approval(
                state, approval_batch, unsafe_idx, cwd, finish, step_block=approval_block,
                source_batch=batch, iteration=iteration, user_text=user_text,
            )
            return

        policy_denied = bool(approval_block) or policy_for_state(state).configured and any(
            admission(state, call_id, name, args, cwd)[0] == "deny"
            for call_id, name, args in batch
        )
        ask_batch = [] if policy_denied else [
            (tc_id, fn_name, fn_args) for tc_id, fn_name, fn_args in batch if fn_name == "AskQuestion"
        ]
        if ask_batch:
            if not claim_terminal_steering(state):
                input_items = refresh_steering_input(state, user_text)
                continue
            ask_results = []
            for tc_id, fn_name, fn_args in ask_batch:
                ask_results.append(_tool_runtime._execute_single_tool(
                    tc_id, fn_name, fn_args, cwd, state, turn_ref=turn_ref,
                ))
            action_log.append(_action_log._tool_action_summary(ask_batch, ask_results, cwd))
            _objective_result_fence.record_tool_evidence_and_checkpoint(
                state, iteration=iteration, batch=ask_batch, tool_results=ask_results,
                user_text=user_text,
            )
            if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
                return
            try:
                question_text, model_preamble, has_questions = question_pause_text(
                    state, content, ask_results, _run_loop_helpers.format_terminal_response, _tool_misc._format_questions_as_markdown,
                )
            except ValueError as exc:
                finish(format_runtime_terminal(
                    state, f"The model omitted an answer ({exc}).",
                    "Ask TARS to retry the question.",
                ), event_type="blocked")
                return
            finish(_context_pressure._consume_cost_policy_warnings(state, question_text),
                   updates={"_pending_questions_preamble": model_preamble} if has_questions else None)
            _log.info(
                "agentic loop paused for user question sid=%s iterations=%d elapsed=%.1fs",
                sid, iteration, time.monotonic() - _turn_start,
            )
            return

        try:
            skills_version_before = int(state.get("_skills_version") or 0)
            tool_results = (
                _objective_steps.execute_step_blocked_batch(
                    approval_block, _tool_batch_entry.execute_tool_batch,
                    batch, cwd, on_progress, state, turn_ref,
                )
                if approval_block else _tool_batch_entry.execute_tool_batch(batch, cwd, on_progress, state, turn_ref)
            )
        except _remote_tool_bridge.TurnSuperseded:
            _log.info("agentic: turn superseded during remote tool wait, stopping")
            return
        if int(state.get("_skills_version") or 0) != skills_version_before:
            instructions, instruction_segments = build_turn_instructions(state, user_text)
        action_log.append(_action_log._tool_action_summary(batch, tool_results, cwd))
        _objective_result_fence.record_tool_evidence_and_checkpoint(
            state, iteration=iteration, batch=batch, tool_results=tool_results,
            user_text=user_text,
        )
        if on_progress:
            on_progress("Thinking — model step…")

        input_items = next_tool_input(
            state, request_batch,
            [*rejected_results, *planning[1], *tool_results] if planning is not None
            else [*rejected_results, *tool_results],
            user_text=user_text,
            model=model, instructions=instructions, chain_mode=chain_mode,
        )

        turn_scratch(state)["_agentic_last_tool_batch"] = list(request_batch)

        if _remote_tool_bridge._turn_was_invalidated(state, turn_ref):
            _log.info("agentic: turn invalidated after tools, stopping")
            return
