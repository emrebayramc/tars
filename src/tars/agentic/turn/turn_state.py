from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from tars import model_provider
from tars.agentic.model.cancellable_provider import run_cancellable_provider
from tars.agentic.objective.conversation_transition import transition_intent_for_current_user
from tars.agentic.usage.execution_budget import filter_legacy_execution_budget_questions
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")

def clear_ephemeral_turn_context(state: dict[str, Any]) -> None:
    """Drop same-turn-only context before starting a fresh agentic turn."""
    from tars.runtime_context import reset_turn_scratch

    reset_turn_scratch(state)
    pending_pr_usage = state.get("_pending_pr_usage_checkpoint")
    if not isinstance(pending_pr_usage, dict) or not pending_pr_usage.get("pr_url"):
        state.pop("_pending_pr_usage_checkpoint", None)
    state.pop("_requested_pr_target", None)
    state.pop("_review_task", None)
    state.pop("_pr_review_execution", None)
    state.pop("_review_scope_ended_turn_id", None)
    state.pop("_review_scope_ended_source_index", None)


def _extras_have_questions(extras: Any) -> bool:
    return isinstance(extras, dict) and bool(
        filter_legacy_execution_budget_questions(extras.get("questions"))
    )


def _turn_has_question_pause(state: dict[str, Any], turn: dict[str, Any]) -> bool:
    if _extras_have_questions(turn.get("extras")):
        return True
    turn_id = turn.get("turn_id")
    if turn_id is None:
        return False
    for msg in reversed(state.get("history") or []):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "assistant" or msg.get("turn_id") != turn_id:
            continue
        return _extras_have_questions(msg.get("extras"))
    return False


def _inherit_interrupted_prior_turn_chain(
    state: dict[str, Any], user_text: str = ""
) -> list[dict[str, Any]]:
    """Recover evidence for retained unfinished work, without authorizing execution.

    Primary admission retains a selected step before the model interprets the
    latest message. Its evidence must accompany that step even without legacy
    classifier state. Iteration checkpoints require their exact typed continuation
    selection. The latest message still decides what to do with retained evidence.
    """
    import tars.agentic.model.llm_runtime as _llm_runtime
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state
    # Defer importing monolith helpers to avoid import cycles during progressive
    # extraction. The monolith exposes these helpers on the `tars.agentic` module
    # namespace, so import it here and call through the module object.


    state.pop("_inherited_question_pause_chain", None)
    turn_scratch(state).pop("_inherited_tool_evidence_source_turn_id", None)
    turn_scratch(state).pop("_inherited_tool_call_ids", None)
    turns = state.get("turns") or []
    if not isinstance(turns, list) or len(turns) < 2:
        return []
    prev_turn = turns[-2]
    if not isinstance(prev_turn, dict):
        return []
    status = prev_turn.get("status")
    question_pause = _turn_has_question_pause(state, prev_turn)
    from tars.agentic.turn.iteration_checkpoint import selected_iteration_checkpoint

    checkpoint = selected_iteration_checkpoint(state, prev_turn, user_text)
    transition_intent = transition_intent_for_current_user(state, user_text)
    primary = primary_scope_for_state(state)
    if primary is not None:
        previous_step = primary.get("previous_step_id")
        selected_scope = primary.get("selected_scope") or (
            primary.get("question_option") or {}
        ).get("scope")
        if (
            not previous_step
            or primary.get("request_step_id") != previous_step
            or selected_scope == "new_goal"
            or primary.get("selected_new_goal")
            or status not in {"interrupted", "failed"} and not question_pause and not checkpoint
        ):
            return []

    failed_stream_timeout = _llm_runtime._turn_failed_on_llm_stream(prev_turn)
    if (primary is None and status != "interrupted"
            and not failed_stream_timeout and not question_pause and not checkpoint):
        return []
    reason = str(prev_turn.get("reason") or "")

    # For AskQuestion pauses we should prioritize continuation: if the previous
    # turn asked a question, inherit its tool chain regardless of the exact
    # corrective wording the user used. For other interruption types, defer to
    # the monolith helper's heuristic.
    if primary is None and not question_pause and not checkpoint:
        if not _llm_runtime._should_inherit_prior_tool_chain(
            status,
            reason,
            failed_stream_timeout,
            user_text,
            transition_intent=transition_intent,
            question_pause=question_pause,
        ):
            _log.info(
                "agentic: not inheriting prior tool chain (status=%s reason=%r user_text=%r)",
                status,
                reason[:120],
                (user_text or "")[:120],
            )
            return []

    prev_id = prev_turn.get("turn_id")
    if not isinstance(prev_id, int):
        return []
    by_turn = state.get("_tool_evidence_by_turn") or {}
    if not isinstance(by_turn, dict):
        if checkpoint:
            raise ValueError("Selected iteration checkpoint has no tool evidence store.")
        return []
    source_id = checkpoint["evidence_source_turn_id"] if checkpoint else prev_id
    prior_chain = by_turn.get(str(source_id))
    if not isinstance(prior_chain, list) or not prior_chain:
        if checkpoint and checkpoint.get("evidence_count") != 0:
            raise ValueError("Selected iteration checkpoint is missing tool evidence.")
        state.pop("_inherited_question_pause_chain", None)
        return []
    inherited: list[dict[str, Any]] = []
    for entry in prior_chain:
        if not isinstance(entry, dict) or not entry.get("call_id"):
            continue
        copied = dict(entry)
        copied["inherited"] = True
        copied["inherited_from_turn_id"] = source_id
        inherited.append(copied)
    if checkpoint and len(inherited) != checkpoint.get("evidence_count"):
        raise ValueError("Selected iteration checkpoint tool evidence is incomplete.")
    if inherited:
        turn_scratch(state)["_inherited_tool_evidence_source_turn_id"] = source_id
        turn_scratch(state)["_inherited_tool_call_ids"] = [str(entry["call_id"]) for entry in inherited]
    else:
        turn_scratch(state).pop("_inherited_tool_evidence_source_turn_id", None)
        turn_scratch(state).pop("_inherited_tool_call_ids", None)
    if inherited and question_pause:
        state["_inherited_question_pause_chain"] = True
    else:
        state.pop("_inherited_question_pause_chain", None)
    return inherited


def _rebuild_read_dedup_from_inherited_chain(
    state: dict[str, Any], chain: list[dict[str, Any]], cwd: str
) -> None:
    """Restore retained read evidence for local revision-aware caching and delegation.

    Remote Read remains a live checkout observation, not an inherited cache hit.
    Replay and evidence tools provide access to the historical source text.
    """
    import tars.agentic.tools.tool_dedup as _tool_dedup
    import tars.agentic.workspace.file_safety as _file_safety
    import tars.agentic.workspace.tool_file_ops as _tool_file_ops


    for entry in chain:
        name = str(entry.get("name") or "")
        try:
            args = json.loads(entry.get("arguments_json") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict):
            continue
        if name in ("MultiFileBulkStrReplace", "Write", "Delete"):
            path_args = (
                [
                    file.get("path") or file.get("file_path")
                    for file in args.get("files", [])
                    if isinstance(file, dict)
                    and isinstance(file.get("path") or file.get("file_path"), str)
                ]
                if name == "MultiFileBulkStrReplace"
                else [args.get("path") or args.get("file_path")]
            )
            result = str(entry.get("output") or "").lstrip().upper()
            if not result.startswith(
                ("ERROR:", "BLOCKED:", "TIMEOUT:", "EXIT CODE:", "DUPLICATE")
            ):
                for path_arg in path_args:
                    if not path_arg:
                        continue
                    resolved = str(Path(_file_safety._resolve_path(path_arg, cwd)).resolve())
                    _tool_file_ops._invalidate_read_cache(resolved, state, revision_changed=True)
        elif name == "Read":
            _tool_dedup._record_remote_read_result(
                name, args, str(entry.get("output") or ""), cwd, state
            )


def finalize_assistant_message(state: dict[str, Any]) -> None:
    """Finalize history through the UI boundary without an eager import cycle."""
    from tars.server.chat_state import _append_assistant

    _append_assistant(state)


def _apply_replay_pressure_budget_if_needed(
    state: dict[str, Any],
    *,
    instructions: str,
    input_items: list[dict[str, Any]],
    user_text: str,
    context_limit_chars: int | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Compact older replay before known-risk oversized model calls.

    The normal replay budget stays generous so ordinary Cursor-shaped turns keep
    verbatim tool evidence. Only once the fully-built prompt crosses the window
    and cost thresholds (``_context_pressure_total_chars``) does waiting for a
    150s stream timeout before shrinking just repeat the failure the user saw in
    session 23c6ec8d. Apply a pressure budget proactively and rebuild the
    iteration input.

    Candidate budgets are measured under `_replay_probe` and only the winner is
    committed. Rebuilding is not read-only: it records replay demotions and
    releases read/search dedup for whatever it left out. Letting every trial
    commit meant one 15k probe told the turn that files still sitting verbatim
    in the prompt were gone, so the model re-read them, which grew the prompt
    and triggered the next probe cascade.
    """
    import tars.agentic.context.context_pressure as _context_pressure
    import tars.agentic.context.iteration_input as _iteration_input
    import tars.agentic.evidence.action_log as _action_log
    import tars.agentic.model.tpm_route as _tpm_route
    import tars.agentic.tools.tool_schema as _tool_schema


    if not state.get("_turn_function_chain"):
        return input_items
    pressure_total_chars = _context_pressure._context_pressure_total_chars(state)
    if context_limit_chars is not None:
        pressure_total_chars = min(pressure_total_chars, max(0, context_limit_chars))
    tools_for_state = tools if tools is not None else _tool_schema._tools_for_state(state)
    total_chars = _tpm_route.agentic_context_total_chars(
        instructions,
        input_items,
        tools=tools_for_state,
    )
    if total_chars <= pressure_total_chars:
        return input_items

    current = state.get("_context_pressure_replay_budget")
    current_budget = current if isinstance(current, int) and current > 0 else None
    original_budget = state.get("_context_pressure_replay_budget")
    best_chars = total_chars
    best_budget: int | None = None
    fitting_budget: int | None = None

    def probe(target_budget: int) -> int:
        nonlocal best_chars, best_budget
        state["_context_pressure_replay_budget"] = target_budget
        rebuilt = _iteration_input._build_iteration_input(state, user_text)
        rebuilt_chars = _tpm_route.agentic_context_total_chars(
            instructions, rebuilt, tools=tools_for_state,
        )
        _log.warning(
            "context pressure: total_chars=%d exceeded %d; replay budget -> %d, "
            "rebuilt total_chars=%d",
            total_chars, pressure_total_chars, target_budget, rebuilt_chars,
        )
        if rebuilt_chars < best_chars:
            best_chars = rebuilt_chars
            best_budget = target_budget
        return rebuilt_chars

    state["_replay_probe"] = True
    try:
        if context_limit_chars is not None:
            inline_chars = sum(
                len(str(entry.get("output") or ""))
                + len(str(entry.get("arguments_json") or ""))
                for entry in state["_turn_function_chain"] if entry.get("call_id")
            )
            low = 1
            high = min(
                inline_chars, _action_log._FUNCTION_REPLAY_INLINE_BYTES_BUDGET,
                (current_budget - 1) if current_budget is not None else inline_chars,
            )
            while low <= high:
                target_budget = (low + high) // 2
                if probe(target_budget) <= pressure_total_chars:
                    fitting_budget = target_budget
                    low = target_budget + 1
                else:
                    high = target_budget - 1
        else:
            first_budget = min(
                current_budget or _action_log._FUNCTION_REPLAY_INLINE_BYTES_BUDGET,
                _action_log._CONTEXT_PRESSURE_REPLAY_BYTES_BUDGET,
            )
            for target_budget in dict.fromkeys((
                first_budget, 30_000, 15_000,
                _action_log._STREAM_FAILURE_FINAL_REPLAY_BUDGET,
            )):
                target_budget = max(1, int(target_budget))
                if target_budget > first_budget or (
                    current_budget is not None and target_budget >= current_budget
                ):
                    continue
                if probe(target_budget) <= pressure_total_chars:
                    break
    finally:
        state.pop("_replay_probe", None)

    selected_budget = fitting_budget if fitting_budget is not None else best_budget
    if selected_budget is None:
        if original_budget is None:
            state.pop("_context_pressure_replay_budget", None)
        else:
            state["_context_pressure_replay_budget"] = original_budget
        return input_items
    state["_context_pressure_replay_budget"] = selected_budget
    return _iteration_input._build_iteration_input(state, user_text)


def _clear_stream_timeout_replay_budget_after_success(state: dict[str, Any]) -> None:
    """Make timeout/context-pressure shrinkage apply only to the retry that needed it.

    A stream timeout is evidence that the *current* LLM call may need a smaller
    replay to complete. Once a later attempt succeeds, keeping any shrunken
    replay budget for every subsequent tool iteration turns continuation work
    into a rotating reread loop: older file bodies disappear, read dedup releases
    them correctly, and the model asks for the same files again. Clear both the
    stream-timeout-specific and the context-pressure replay budgets after a
    successful LLM response so normal subsequent iterations restore the full
    working set.
    """
    state.pop("_stream_timeout_replay_budget", None)
    # Also clear the context pressure replay budget after a successful LLM
    # call. Leaving it set across iterations causes persistent aggressive
    # compaction and the re-read loop observed in real sessions.
    state.pop("_context_pressure_replay_budget", None)


def _try_non_stream_recovery_call(
    state: dict[str, Any],
    *,
    resp_kwargs: dict[str, Any],
    instructions: str,
    user_text: str,
    hard_timeout: int,
    turn_ref: object = None,
    expected_steering_ids: tuple[str, ...] | None = None,
) -> Any | None:
    """Try bounded non-streaming recovery with a smaller replay after a stream failure."""
    import tars.agentic.context.iteration_input as _iteration_input
    import tars.agentic.evidence.action_log as _action_log
    import tars.agentic.model.llm_runtime as _llm_runtime
    import tars.agentic.turn.turn_state as _turn_state
    from tars.agentic.context.context_pressure import _model_max_output_tokens
    from tars.agentic.model.llm_retry import (
        TurnModelCancelledError,
        wait_for_connection,
        wait_for_turn_retry,
    )
    from tars.agentic.model.request_admission import admit_primary_request
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

    if _turn_was_invalidated(state, turn_ref):
        return None
    # Limit the replay budgets to the configured final worst-case budget.
    stream_budget_raw = state.get("_stream_timeout_replay_budget")
    stream_budget_val = int(stream_budget_raw or _action_log._STREAM_FAILURE_FINAL_REPLAY_BUDGET)
    state["_stream_timeout_replay_budget"] = min(
        stream_budget_val,
        _action_log._STREAM_FAILURE_FINAL_REPLAY_BUDGET,
    )
    context_budget_raw = state.get("_context_pressure_replay_budget")
    context_budget_val = int(context_budget_raw or _action_log._STREAM_FAILURE_FINAL_REPLAY_BUDGET)
    state["_context_pressure_replay_budget"] = min(
        context_budget_val,
        _action_log._STREAM_FAILURE_FINAL_REPLAY_BUDGET,
    )
    input_snapshot = _iteration_input._build_iteration_input(state, user_text)
    input_snapshot = _turn_state._apply_replay_pressure_budget_if_needed(
        state,
        instructions=instructions,
        input_items=input_snapshot,
        user_text=user_text,
    )
    kwargs = dict(resp_kwargs)
    kwargs.pop("previous_response_id", None)
    kwargs["stream"] = False
    kwargs["force_timeout"] = min(int(kwargs.get("force_timeout") or hard_timeout), hard_timeout)
    state.pop("_last_non_stream_recovery_error", None)
    max_attempts = len(_action_log._NON_STREAM_RECOVERY_RATE_LIMIT_BACKOFFS_S) + 1
    for attempt in range(max_attempts):
        if _turn_was_invalidated(state, turn_ref):
            return None
        admitted = admit_primary_request(
            state, model=kwargs["model"], requested_output=_model_max_output_tokens(kwargs["model"]),
            instructions=instructions, input_snapshot=input_snapshot, tools=kwargs.get("tools"),
            response_format=kwargs.get("text"), user_text=user_text, chained=False,
        )
        input_snapshot = admitted.input_snapshot
        prepared_input = admitted.prepared_input
        if (expected_steering_ids is not None
                and prepared_input.steering_ids != expected_steering_ids):
            from tars.turn_steering import STEERING_PENDING

            return STEERING_PENDING
        kwargs["input"] = prepared_input.items
        kwargs["max_output_tokens"] = admitted.max_output_tokens
        try:
            prepared_input.record_attempt(state)
            resp = run_cancellable_provider(
                kwargs, state, turn_ref, kwargs["force_timeout"], stream=False,
            )
            state.pop("_last_non_stream_recovery_error", None)
            return resp, prepared_input
        except TurnModelCancelledError:
            return None
        except (model_provider.ContentPolicyViolationError, model_provider.ResponseOutputLimitError):
            raise
        except Exception as exc:
            if _turn_was_invalidated(state, turn_ref):
                return None
            state["_last_non_stream_recovery_error"] = _llm_runtime._short_exception_for_user(exc)
            if (
                _llm_runtime._is_rate_limit_exception(exc)
                and attempt < len(_action_log._NON_STREAM_RECOVERY_RATE_LIMIT_BACKOFFS_S)
            ):
                sleep_s = _action_log._NON_STREAM_RECOVERY_RATE_LIMIT_BACKOFFS_S[attempt]
                warn_msg = (
                    "non-stream recovery rate limited (attempt %d/%d); "
                    "sleeping %.0fs before retry: %s"
                )
                _log.warning(
                    warn_msg,
                    attempt + 1,
                    max_attempts,
                    sleep_s,
                    exc,
                )
                _llm_runtime._emit_progress_if_possible(
                    state,
                    f"Model recovery was rate-limited; retrying in {int(sleep_s)}s…",
                )
                if not wait_for_turn_retry(state, turn_ref, sleep_s):
                    return None
                continue
            if (
                isinstance(exc, model_provider.APIConnectionError)
                and attempt < max_attempts - 1
                and wait_for_connection(
                    state, turn_ref, kwargs["model"], kwargs.get("api_base"), attempt,
                )
            ):
                continue
            _log.error(
                "non-stream recovery call failed after %d attempt(s): %s: %s",
                attempt + 1,
                type(exc).__name__,
                exc,
            )
            return None
    return None
