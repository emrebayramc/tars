from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")


def process_model_terminal(
    content, state, emit, finish, format_response, cost_warnings,
    session_id, iteration, started_at, *, response_output=None, response_id=None,
    response_status=None, model="",
):
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.terminal.terminal_decision import continuation_for_working
    from tars.turn_steering import refresh_steering_input, steering_lock, steering_pending

    with steering_lock(state):
        turn_scratch(state).pop("_terminal_contract_repair_input", None)
        if steering_pending(state):
            return refresh_steering_input(state, state.get("_current_user_text") or "")
        from tars.agentic.terminal.terminal_diagnostics import stage_terminal_response
        from tars.agentic.terminal.terminal_transport import (
            terminal_presentation_content,
            terminal_tool_content,
            uses_terminal_tool,
        )

        message_content = content
        if uses_terminal_tool(model):
            content = terminal_presentation_content(response_output or [], message_content)
        stage_terminal_response(state, content, response_output, response_id)
        stage = "provider_response"
        try:
            if response_status not in {None, "completed"}:
                raise ValueError(f"provider response is {response_status}, not completed")
            from tars.agentic.turn.run_loop_helpers import response_refusal_text

            refusal = response_refusal_text(response_output or [])
            if refusal:
                if turn_scratch(state).get("_citation_repair_source"):
                    raise ValueError("citation repair did not return a corrected decision")
                turn_scratch(state).pop("_terminal_response_source", None)
                finish(refusal, event_type="blocked", updates={"_terminal_next_action": None})
                return None
            if uses_terminal_tool(model):
                stage = "terminal_transport"
                terminal_content = terminal_tool_content(response_output or [])
                content = terminal_content
            stage = "working"
            working_input = continuation_for_working(content, state, emit)
        except (ValueError, ObjectiveRuntimeError) as error:
            from tars.agentic.terminal.terminal_contract_repair import terminal_contract_repair_input

            repair = terminal_contract_repair_input(content, state, error, emit)
            if repair is not None:
                return repair
            reject_model_terminal(content, state, error, finish, session_id, stage=stage)
            return None
        if working_input is not None:
            turn_scratch(state).pop("_terminal_response_source", None)
            return working_input
        next_input = complete_model_terminal(
            content, state, emit, format_response, finish, cost_warnings,
            session_id, iteration, started_at,
        )
        turn_scratch(state).pop("_terminal_response_source", None)
        return next_input


def format_runtime_terminal(state: dict[str, Any], answer: str, next_action: str) -> str:
    from tars.agentic.terminal.terminal_decision import TerminalDecision

    return TerminalDecision(
        answer=answer, status="blocked", next_action=next_action, next_action_kind="input",
    ).render()


def reject_model_terminal(
    content: str, state: dict[str, Any], error: Exception, finish: Any, session_id: object,
    *, stage: str = "terminal",
) -> None:
    """Preserve the answer, but never admit actions from a rejected terminal decision."""
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.terminal.terminal_diagnostics import record_terminal_failure
    from tars.agentic.terminal.terminal_rendering import format_terminal_response
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_terminal_failure(state, content, error, stage)
    record_execution_event(
        state, "terminal_protocol_error", status="unclassified",
        error_type=type(error).__name__, error_detail=str(error),
    )
    details = getattr(error, "details", None) or {}
    reason = (
        "FinishTurn missing or malformed" if stage == "terminal_transport"
        else error.status if isinstance(error, ObjectiveRuntimeError)
        else type(error).__name__
    )
    diagnostic = (
        "TARS rejected this turn's terminal decision "
        f"({stage}: {reason}). The answer above was preserved, "
        "but no continuation or approval was admitted."
    ) if details.get("issue") not in {"unfinished_authorized_work", "missing_root_completion"} else (
        "TARS left this task open because some of its steps have no recorded result."
    )
    original = (turn_scratch(state).get("_citation_repair_source") or {}).get("content")
    try:
        text = format_terminal_response(
            original or content, state, include_next_action=False, diagnostic=diagnostic,
        )
    except ValueError:
        finish(
            "TARS could not publish the model's answer; no task result was confirmed.",
            event_type="blocked", updates={"_terminal_next_action": None},
        )
    else:
        finish(text, event_type="blocked", updates={"_terminal_next_action": None})
    _log.error("rejected terminal response sid=%s err=%s", session_id, error, exc_info=True)


def _complete_active_task(decision: Any, state: dict[str, Any]) -> None:
    """Close the checklist task this turn worked on; an Objective Tree records its own completion."""
    from tars.agentic.objective.objective_compatibility import tree_enabled
    from tars.runtime_context import turn_resources

    if decision is None or decision.status != "completed" or tree_enabled(state):
        return
    if decision.next_action_kind == "execute" and decision.next_action_scope != "new_goal":
        return
    # Tasks left active by earlier turns went back to pending when this turn started.
    tasks = state.get("_task_list") or {}
    active = {
        task_id: {**task, "status": "completed"}
        for task_id, task in tasks.items() if task.get("status") == "in_progress"
    }
    if not active:
        return
    state["_task_list"] = {**tasks, **active}
    state["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    signal_sse = turn_resources(state).signal_sse
    if callable(signal_sse):
        signal_sse()


def complete_model_terminal(
    content: str, state: dict[str, Any], emit: Any, format_response: Any, finish: Any,
    cost_warnings: Any, session_id: object, iteration: int, started_at: float,
) -> list[dict[str, Any]] | None:
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.primary.primary_terminal_contract import commit_terminal_contract
    from tars.agentic.pull_requests.pr_review_profile import fix_review_handoff, record_completed_pr_review
    from tars.agentic.terminal.terminal_decision import terminal_decision
    from tars.agentic.turn.turn_outcome import record_execution_event
    from tars.agentic.turn.turn_question import terminal_approval_updates

    stage = "decision"
    try:
        decision = terminal_decision(content)
        from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

        if decision is None and primary_scope_for_state(state) is not None:
            raise ValueError("primary response did not contain a structured terminal decision")
        repair_source = turn_scratch(state).get("_citation_repair_source")
        if repair_source is not None and (decision is None or decision.answer.strip() != repair_source["answer"]):
            raise ValueError("citation repair must preserve the original answer")
        stage = "presentation"
        text = format_response(content, state)
        stage = "terminal_contract"
        if decision is not None and turn_scratch(state).get("_completion_citation_repair"):
            from tars.agentic.terminal.terminal_read_repair import require_supported_repair

            require_supported_repair(state, decision)
        if (decision is not None
                and decision.execution_scope != "answer"
                and not turn_scratch(state).get("_terminal_proposal_repair")
                and not turn_scratch(state).get("_terminal_control_repair_only")
                and not turn_scratch(state).get("_completion_citation_repair")
                and (handoff := fix_review_handoff(state, decision))):
            from tars.agentic.terminal.terminal_decision import continued_terminal_input

            for key in ("_citation_repair_source", "_completion_rejection_used", "_terminal_repair_was_working"):
                turn_scratch(state).pop(key, None)
            return continued_terminal_input(state, text, handoff)
        question_updates = terminal_approval_updates(state, content)
        stage = "review_scope"
        if (decision is not None and decision.review_scope_action == "end"
                and state.get("_objective_delegation") is not None):
            raise ObjectiveRuntimeError("restricted_tool", "a delegated worker cannot end review scope")
        from tars.agentic.context.response_chain_tracking import terminal_output_updates

        stage = "terminal_receipt"
        receipt_updates = terminal_output_updates(state, decision)
    except (ValueError, ObjectiveRuntimeError) as exc:
        reject_model_terminal(content, state, exc, finish, session_id, stage=stage)
        return
    from tars.agentic.terminal.terminal_rendering import terminal_action_data, terminal_action_offer

    updates = {
        "_terminal_next_action": terminal_action_offer(content, text),
        **question_updates,
        **receipt_updates,
    }

    def admit_terminal() -> None:
        blocker = decision.blocker_call_id if decision is not None else ""
        from tars.agentic.evidence.tool_evidence_ref import EVIDENCE_REF_PREFIX, resolve_tool_evidence_refs

        if blocker.startswith(EVIDENCE_REF_PREFIX):
            from tars.agentic.objective.objective_work_view import ObjectiveContractError

            resolved = resolve_tool_evidence_refs(state, {blocker}).get(blocker)
            if resolved is None:
                raise ObjectiveContractError(
                    "invalid_acceptance", "unmatched blocker reference",
                    issue="unknown_call", source_call_id=blocker,
                )
            blocker = resolved
        commit_terminal_contract(decision, state)
        if decision is not None:
            if updates["_terminal_next_action"] is not None:
                # Admission can separate the offer from the goal this turn finished.
                updates["_terminal_next_action"] = terminal_action_data(decision.model_dump_json())
            from tars.agentic.pull_requests.delivery_context import record_delivery_assessment
            from tars.agentic.pull_requests.pr_review_profile import end_review_scope

            if decision.review_scope_action == "end":
                end_review_scope(
                    state, review_finished=True, completed_read_only=decision.status == "completed",
                )
            elif decision.status == "completed" and decision.execution_scope != "answer":
                record_completed_pr_review(state)
            record_delivery_assessment(state, decision.delivery_assessment)
        record_execution_event(
            state, "terminal",
            status=decision.status if decision is not None else "unclassified",
            iteration=iteration, call_id=blocker,
        )
        _complete_active_task(decision, state)

    try:
        finish(
            cost_warnings(state, text),
            updates=updates,
            before_publish=admit_terminal,
        )
    except (ValueError, ObjectiveRuntimeError) as exc:
        from tars.agentic.terminal.terminal_contract_repair import terminal_contract_repair_input

        repair = terminal_contract_repair_input(content, state, exc, emit)
        if repair is not None:
            return repair
        reject_model_terminal(content, state, exc, finish, session_id, stage="planning")
        return
    _log.info(
        "turn END sid=%s iterations=%d elapsed=%.1fs",
        session_id, iteration, time.monotonic() - started_at,
    )


def publish_terminal_response(
    state: dict[str, Any],
    text: str,
    action_log: list[str],
    compress_action_log: Any,
    emit: Any,
    turn_was_invalidated: Any,
    turn_ref: object,
    *,
    event_type: str = "done",
    updates: dict[str, Any] | None = None,
    before_publish: Callable[[], None] | None = None,
    allow_unprocessed_steering: bool = False,
) -> bool:
    """Format locally, then fence all terminal publication against worker revocation."""
    if allow_unprocessed_steering and event_type != "blocked":
        raise ValueError("unprocessed steering may only accompany a blocked response")
    if turn_was_invalidated(state, turn_ref):
        return False
    from tars.turn_steering import claim_terminal_steering

    if not claim_terminal_steering(state, allow_unprocessed=allow_unprocessed_steering):
        return False
    if allow_unprocessed_steering:
        from tars.turn_steering import steering_ids

        submitted = set(turn_scratch(state).get("_steering_model_ids") or [])
        unprocessed = [
            message_id for message_id in steering_ids(state) if message_id not in submitted
        ]
        if unprocessed:
            text += (
                f"\n\n{len(unprocessed)} in-turn message(s) were saved but not processed "
                "by the selected model."
            )
    evidence_state = {**state, **(updates or {})}
    carryover = compress_action_log("\n\n".join(action_log), text, evidence_state)
    if turn_was_invalidated(state, turn_ref):
        return False
    if before_publish is not None:
        before_publish()
    from tars.agentic.subagents.background_delivery import (
        cancel_running_background,
        finish_completed_background,
    )
    from tars.agentic.turn.turn_outcome import recorded_outcome

    completed = (
        event_type == "done" and not evidence_state.get("_pending_questions")
        and recorded_outcome(state) == "completed"
    )
    cancelled = (
        finish_completed_background(state) if completed else cancel_running_background(state)
    )
    for task_id in cancelled:
        emit({"type": "progress", "text": f"Cancelling unfinished subagent {task_id}"})
    state.update(updates or {})
    state["assistant_text"] = text
    from tars.agentic.turn.turn_outcome import record_execution_event

    if event_type == "approval" or state.get("_pending_questions"):
        record_execution_event(state, "awaiting_input", status="needs_input")
    elif event_type == "blocked":
        record_execution_event(state, "runtime_blocked", status="blocked")
    state["_consecutive_turn_timeouts"] = 0
    if carryover:
        state["_turn_action_log"] = carryover
    else:
        state.pop("_turn_action_log", None)
    emit({"type": event_type, "text": text})
    return True


