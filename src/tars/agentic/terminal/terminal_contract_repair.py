"""Return rejected terminal controls to the same visible model turn once."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_work_view import ObjectiveContractError
from tars.agentic.primary.primary_work_completion import (
    NON_OUTCOME_EVIDENCE_TOOLS,
    REPAIRABLE_CITATION_ISSUES,
)
from tars.runtime_context import turn_scratch

_CHOICE_ISSUES = {"optional_follow_up", "unselected_behavior_change", "unselected_user_choice"}
_REPORTED_RUN = (
    "If the user only asked to run it and hear the outcome, the reported failure is the answer: keep it, "
    "with status=completed, execution_scope=answer and null work_selection and delivery_assessment. "
    "That does not apply to a run meant to change, fix or deliver something. Otherwise: "
)
_STOPPED_CHANGE = (
    "If the user asked for this change and told you to leave whatever the check shows, that is finished: keep the "
    "answer, with status=completed, execution_scope=goal, null work_selection and delivery_assessment, "
    "no_next_action_scope=user_limit and the user's instruction as no_next_action_reason. Otherwise: "
)


def terminal_contract_repair_input(content, state, error, emit):
    if not isinstance(error, ObjectiveContractError):
        return None
    issue = error.details.get("issue")
    invalid_reference = issue in REPAIRABLE_CITATION_ISSUES
    bad_citation = issue == "ineligible_observation"
    bad_decision = issue in {
        "missing_root_decision", "missing_follow_up_reason",
        "invalid_root_criterion", "invalid_root_decision", "missing_review_snapshot",
        "settled_root_work", "unscoped_no_next_action", "missing_root_completion",
        *_CHOICE_ISSUES, "missing_action_basis", "required_follow_up",
        "unfinished_authorized_work", "answer_scope_work", "invalid_terminal_fields",
        "root_revision_requires_reconciliation", "invalid_constraint_retirement",
        "missing_answer", "unknown_node",
    }
    if not invalid_reference and not bad_citation and not bad_decision:
        return None
    scratch = turn_scratch(state)
    # The rejected content may fail terminal_decision() itself; extract only
    # what the correction needs without re-validating the rejected controls.
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    answer = str(data.get("answer") or "").strip()
    if not answer and issue not in {"missing_answer", "invalid_terminal_fields"}:
        return None
    kind = data.get("next_action_kind") or "none"
    resume_work = data.get("execution_scope") == "goal" and issue in {
        "unfinished_authorized_work", "missing_root_completion", "unscoped_no_next_action", "failed_execution",
    }
    if resume_work:
        if scratch.get("_terminal_control_repair_only"):
            return None
        recorded = (state.get("_tool_evidence_by_turn") or {}).get(str(state.get("_current_turn_id"))) or []
        evidence = (
            tuple(scratch.get("_steering_model_ids") or []),
            tuple(sorted({
                entry["call_id"] for entry in [*recorded, *(state.get("_turn_function_chain") or [])]
                if entry.get("call_id") and "output" in entry and not entry.get("inherited")
                and entry.get("name") not in NON_OUTCOME_EVIDENCE_TOOLS
            })),
        )
        if scratch.get("_goal_stop_repair_evidence") == evidence:
            return None
        scratch["_goal_stop_repair_evidence"] = evidence
        scratch.pop("_completion_citation_repair", None)
        scratch.pop("_citation_repair_source", None)
    else:
        if scratch.get("_completion_rejection_used"):
            return None
        scratch["_completion_rejection_used"] = True
    working_repair = (not resume_work and data.get("status") == "working"
                      and issue not in _CHOICE_ISSUES and issue != "answer_scope_work")
    scratch["_terminal_repair_was_working"] = working_repair
    failures = []
    if invalid_reference:
        from tars.agentic.terminal.terminal_decision import TerminalDecision
        from tars.agentic.terminal.terminal_read_repair import begin_citation_repair

        failures = begin_citation_repair(state, TerminalDecision.model_validate(data), error)
    stale = issue == "stale_read" or any(f["issue"] == "stale_read" for f in failures)
    failed = issue == "failed_execution" or any(f["issue"] == "failed_execution" for f in failures)
    # A correction must not turn a request the model called unmet into a finished one.
    completed = data.get("status") == "completed"
    reported_run = _REPORTED_RUN + _STOPPED_CHANGE if completed else ""
    scratch["_terminal_control_repair_only"] = not resume_work and not stale
    if issue in _CHOICE_ISSUES:
        scratch["_terminal_proposal_repair"] = (issue, data.get("follow_up_requested") is True)
    from tars.turn_steering import release_terminal_steering

    release_terminal_steering(state)
    source = scratch.pop("_terminal_response_source", None) or {}
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_execution_event(
        state, "terminal_repair", status="working",
        error_type=type(error).__name__, error_detail=str(error),
    )
    field_errors = error.details.get("errors") if issue == "invalid_terminal_fields" else None
    emit({"type": "progress", "text": "Correcting the terminal decision..." + (
        " " + json.dumps(field_errors, ensure_ascii=False) if field_errors else ""
    )})
    repair_context = answer
    if issue == "missing_review_snapshot":
        expected = error.details.get("expected_head")
        missing = (
            f"No live snapshot of the pushed fix {expected} was confirmed. "
            if expected else "No live snapshot for the current PR review was confirmed. "
        )
        correction = (
            missing + "Report the review as blocked with review_scope_action=none, "
            "without offering an executable action or claiming merge readiness. "
            "Do not use an earlier checkout as a substitute."
        )
    elif issue == "settled_root_work":
        # These fields were not in the visible answer and would be lost on replay.
        repair_context = json.dumps({
            key: data[key] for key in (
                "answer", "follow_up_requested", "next_action", "next_action_kind",
                "next_action_prerequisite", "no_next_action_reason", "no_next_action_scope",
                "constraint_selection",
            ) if key in data
        }, ensure_ascii=False)
        correction = (
            "The earlier objective is settled and no work was selected for this request. "
            "Leave work_selection and delivery_assessment null. "
            "Keep any newly source-quoted standing preference in constraint_selection. "
            "Keep a feasible executable proposal as next_action_kind=execute with "
            "next_action_scope=new_goal: it is new selectable work, not a continuation "
            "of settled work. If no action is feasible and the user requested one, "
            "state why in no_next_action_reason."
        )
    elif issue == "invalid_terminal_fields":
        repair_context = content
        correction = (
            f"These terminal fields failed validation: {json.dumps(field_errors, ensure_ascii=False)}. "
            "Correct each of them."
        )
    elif issue == "missing_answer":
        repair_context = content
        correction = "Keep the other fields if they are right."
    elif issue == "unknown_node":
        repair_context = content
        correction = (
            f"work_selection names steps that do not exist: {error.details['unknown_node_ids']}. "
            f"The active step is {error.details['active_node_id']} and the root is {error.details['root_id']}. "
            "Copy these IDs exactly."
        )
    elif issue == "answer_scope_work":
        correction = (
            "For an informational answer leave work_selection null, set review_scope_action "
            "to none and return a final decision; the inherited work stays where it is."
        )
    elif failed and resume_work:
        repair_context = content
        correction = (
            f"Rejected execution citations: {json.dumps(failures, ensure_ascii=True)}. "
            + reported_run +
            "Withdraw unsupported completions. Use a successful observation proving the same criterion "
            "or continue authorized work to resolve the failure. Check external effects first; never "
            "repeat a side effect just to obtain evidence. A failed call alone is not a blocker."
        )
    elif stale:
        repair_context = content
        correction = (
            f"First rejection: {error.details['source_call_id']} ({issue}). "
            f"Rejected completion citations: {json.dumps(failures, ensure_ascii=True)}. "
            "Read the relevant file again if needed. Keep a factual claim only "
            "if an independent current result supports it; otherwise qualify or withdraw "
            "the claim, omit the unsupported completion, and report status=blocked. "
            "Do not cite the stale read through a lookup."
        )
    elif failed:
        repair_context = content
        correction = (
            "At least one cited execution failed. "
            f"Rejected completion citations: {json.dumps(failures, ensure_ascii=True)}. "
            + reported_run +
            "Cite an existing successful observation only if it proves the same criterion. "
            "Otherwise withdraw the claim, omit the unsupported completion and report status=blocked. "
            "Do not substitute answer evidence for an observation."
        )
    elif invalid_reference:
        scratch["_citation_repair_source"] = {"content": content, "answer": answer}
        repair_context = content
        call_id = error.details["source_call_id"]
        problem = f"The cited evidence does not resolve: {json.dumps(failures or [call_id], ensure_ascii=True)}. "
        correction = problem + (
            "Use an exact evidence_ref from an applicable saved tool result. "
            "If no available result proves the criterion, omit that completion; "
            "do not change the criterion to accept the answer as a substitute."
        )
    elif bad_citation and error.details.get("tool") not in NON_OUTCOME_EVIDENCE_TOOLS:
        repair_context = content
        correction = (
            f"The result of {error.details.get('tool')} ({error.details.get('source_call_id')}) "
            "cannot prove completion. Report what happened without claiming the action succeeded. "
            "Withdraw that completion or cite an existing successful observation. Do not retry "
            "declined, blocked or interrupted actions. If the outcome is unavailable, report blocked."
        )
    elif bad_citation:
        correction = (
            "Your terminal work_selection cited a planning/control result "
            f"({error.details.get('tool')}, {error.details.get('source_call_id')}) "
            "as outcome evidence. For an informational request use execution_scope=answer "
            "and leave work_selection null. Otherwise cite observations that prove the work."
        )
    elif issue == "unfinished_authorized_work":
        repair_context = content
        correction = (_STOPPED_CHANGE if completed else "") + (
            "The user authorized the whole outcome, not just the last experiment. "
            "If existing observations establish the requested root criteria, complete the root "
            "with those receipts and hand off. Otherwise continue feasible required work now. "
            "Additional confidence is not a requirement. A partial-source gap does not block the entire goal. "
            "Only stop as blocked when a source-linked hold scoped to root explains why "
            "all remaining work is gated. Offer the concrete unblocking action when useful; "
            "never weaken the success criteria or invent missing evidence."
        )
    elif issue == "root_revision_requires_reconciliation":
        repair_context = content
        correction = (
            f"Root revision rejected: {json.dumps(error.details, ensure_ascii=False)}. "
            "Do not revise a root through work_selection or change its criteria to make evidence fit. "
            "Only an unchanged current-turn root may bind final-answer evidence. Withdraw unsupported "
            "completions; preserve the root and narrow the delivery assessment if needed. "
            "Actual goal changes require reconcile_root from the planning pack with a correction reason "
            "or direct user source_quote, not a terminal metadata edit."
        )
    elif issue == "invalid_constraint_retirement":
        repair_context = content
        correction = (
            f"Restriction retirement rejected: {json.dumps(error.details, ensure_ascii=False)}. "
            "Use each exact known restriction ID at most once in retired_constraint_ids, with a nonempty "
            "retirement_reason explaining the correction or a matching current-user retirement_quote. "
            "Do not guess IDs or retire still-applicable restrictions. Omit the retirement if unsupported."
        )
    elif issue == "missing_root_completion":
        repair_context = content
        correction = (_STOPPED_CHANGE if completed else "") + (
            f"You assessed root {error.details['root_id']} as delivered. Include "
            f"expected_revision={error.details['revision']} in work_selection and complete its "
            f"criteria {error.details['criteria']} using existing observations, completing finished "
            "children first. Read-only reviews also need this receipt; null node_id completes only the "
            "active child, not the root. Use evidence_kind=answer with source_call_ids=[] only when the "
            "final answer itself delivers that criterion on a current-turn root; never substitute it for "
            "workspace or external work. If a required part could not run or complete, set "
            "delivery_assessment.status to in_progress or blocked instead of delivered."
        )
    elif issue == "required_follow_up":
        repair_context = content
        correction = (
            f"The user asked for follow-up and these required steps remain: {error.details['required_nodes']}. "
            "Name a useful next action, cite receipts for work already completed, or explain a genuine "
            "root-wide blocker. Do not substitute an optional measurement."
        )
    elif issue in _CHOICE_ISSUES or issue == "missing_action_basis":
        repair_context = content
        correction = {
            "unselected_user_choice": "Keep the pending question or approval, set status=needs_input, "
                                      "and leave next_work null. Wait for the user's decision.",
            "optional_follow_up": "Describe extra coverage as a caveat, with next_action_kind=none and "
                                  "next_work=null. If follow-up was requested, explain why no further work is "
                                  "required for this step, or offer the optional check separately as new_goal. "
                                  "Do not relabel the check as required_work.",
            "unselected_behavior_change": "State what the user chose and how the alternative behaves differently. "
                                          "Ask which behavior they want with next_action_kind=input; do not select "
                                          "or implement the replacement. An experiment is not a design choice. "
                                          "If follow-up was requested, you may offer it separately as new_goal.",
            "missing_action_basis": "Classify the executable proposal by its actual relation to the requested "
                                    "outcome. Use next_action_basis=null if there is no executable proposal.",
        }[issue]
    elif issue == "unscoped_no_next_action":
        repair_context = content
        correction = (
            "A root-wide no-action reason cannot select more work. If the root is unfinished "
            "and blocked, reaffirm an applicable root-scoped hold and its unblock condition. "
            "An individual tool failure or case hold is insufficient. Offer a feasible action that "
            "would change the root decision if one exists. If only this evidence path is "
            "exhausted, scope the reason to current_step and preserve the remaining root work."
        )
    elif issue == "missing_follow_up_reason":
        correction = (
            "A next action was requested but none was proposed. Keep the root "
            "delivery assessment grounded in the evidence: preserve a delivered "
            "root, or assess an unfinished root as in_progress or blocked. Give "
            "an applicable assessment a nonempty current_decision. Propose a "
            "useful next action with matching controls if one exists; otherwise "
            "set next_action_impact to null and explain specifically in "
            "no_next_action_reason why none is available."
        )
    elif kind == "none":
        correction = (
            "The focused root remains unfinished. Report the root deliverable as "
            "in_progress or blocked with a nonempty current_decision. Propose a "
            "useful next action with matching controls and decision impact if "
            "one exists; otherwise set next_action_impact to null and explain "
            "in no_next_action_reason why none is available now."
        )
    else:
        correction = (
            "Your same-goal next action lacks a valid root decision transition. "
            "Assess the unfinished root as in_progress or blocked, not the completed "
            "substep. Provide current_decision and "
            "next_action_impact naming a focused-root criterion. For favorable and "
            "unfavorable outcomes, say whether the current decision changes and "
            "give the resulting decision; repeat current_decision exactly when unchanged. "
            "At least one outcome must advance a root acceptance gap, resolve a prerequisite, "
            "rule out a viable approach, or change delivery. Independent holds may remain. "
            "If neither outcome advances the request, choose other useful work or explain why "
            "none is available."
        )
        expected = error.details.get("expected_criterion_ids")
        if expected is not None:
            correction += f" Focused-root criterion IDs: {expected}."
    answer_instruction = (
        "You sent no answer, so the user saw nothing. Write the answer for the user. "
        if not answer else
        "Your delivery claim needs a root completion receipt. "
        if issue == "missing_root_completion" else
        "Your premature final answer was not published. Reassess the remaining work. "
        if resume_work else
        "Your answer was not published; correct it to reflect the missing PR review. "
        if issue == "missing_review_snapshot" else
        "Your answer was not published. Correct any claim affected by stale evidence. "
        if stale else
        "Your answer was not published. Correct any claim based on a failed execution. "
        if failed else
        "Your answer was not published. Correct the unsupported result. "
        if bad_citation and error.details.get("tool") not in NON_OUTCOME_EVIDENCE_TOOLS else
        "Your answer was not published. Correct the proposed handoff. "
        if issue in _CHOICE_ISSUES else
        "Your answer was not published; its text is preserved. Reissue the same "
        "answer with corrected terminal controls. "
    )
    instruction = (
        answer_instruction + correction
        + " Do not cite planning/control calls as outcome evidence. An executable "
        "same-goal follow-up needs an applicable assessment, a focused-root "
        "criterion ID, and favorable/unfavorable decisions relative to "
        "current_decision. A bounded handoff needs no offer and, unless follow-up was requested, no stopping reason."
        + (
            " If required work remains feasible, use working with a concrete selected step. "
            "Otherwise hand off the supported result. Do not repeat completed work to repair its bookkeeping."
            if resume_work else
            " Use only a permitted Read to refresh evidence, or qualify the answer now. "
            "Completion requires current observation evidence for the rejected criterion, regardless of wording."
            if stale else
            " Reissue the working decision with corrected controls. Do not call tools "
            "until that update is accepted; it will resume the already-authorized work. "
            "Working cannot bind final-answer evidence; omit unsupported completions."
            if working_repair else
            " Return a final decision. Do not rerun tools or change the user's task "
            "to repair this metadata."
        )
    )
    from tars.agentic.terminal.terminal_transport import TERMINAL_TOOL_NAME

    calls = source.get("function_calls") or []
    call = calls[0] if len(calls) == 1 and (
        calls[0]["name"] == TERMINAL_TOOL_NAME and calls[0]["call_id"]
        and calls[0]["arguments"] == content
    ) else None
    return _repair_iteration_input(state, source, call, content, repair_context, instruction)


def _repair_iteration_input(state, source, call, content, repair_context, instruction):
    from tars.agentic.context.iteration_input import _build_iteration_input
    from tars.agentic.context.response_chaining import (
        record_response_chain_tool_outputs,
        response_chain_candidate,
    )
    from tars.agentic.terminal.terminal_transport import TERMINAL_TOOL_NAME

    scratch = turn_scratch(state)
    chain = state.get("_response_chaining") or {}
    same_response = (
        source.get("turn_uid") == state.get("_current_turn_uid")
        and source.get("response_id") == chain.get("candidate_response_id")
        and chain.get("candidate_turn_id") == state.get("_current_turn_id")
    )
    if call is not None:
        output = {"type": "function_call_output", "call_id": call["call_id"], "output": instruction}
        replay = [{
            "type": "function_call", "call_id": call["call_id"],
            "name": TERMINAL_TOOL_NAME, "arguments": content,
        }, output]
        incremental = [output]
        if same_response and call["call_id"] in chain.get("required_tool_call_ids", []):
            # This is a rejection receipt, not evidence of an accepted completion.
            record_response_chain_tool_outputs(state, tool_call_ids=[call["call_id"]])
        else:
            same_response = False
    else:
        incremental = [{"role": "developer", "content": instruction}]
        replay = [{"role": "assistant", "content": repair_context}, *incremental]
    # Local retries must retain the rejected controls and correction even if the
    # provider expires, changes model, or requires a pressure-driven replay.
    scratch["_terminal_contract_repair_input"] = replay
    candidate, _ = response_chain_candidate(
        state, current_turn_id=state.get("_current_turn_id"),
        current_model=state.get("_agentic_model"),
    ) if same_response else (None, None)
    if candidate:
        scratch["_response_chaining_next_input"] = "tool_outputs"
        return incremental
    scratch["_response_chaining_next_input"] = "full_replay"
    current = str(state.get("_current_user_text") or state.get("user_text") or "")
    return _build_iteration_input(state, current)
