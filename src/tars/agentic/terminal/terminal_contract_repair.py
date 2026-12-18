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
    if not answer:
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
    scratch["_terminal_control_repair_only"] = not resume_work and not stale
    if issue in _CHOICE_ISSUES:
        scratch["_terminal_proposal_repair"] = (issue, data.get("follow_up_requested") is True)
    from tars.turn_steering import release_terminal_steering

    release_terminal_steering(state)
    source = scratch.pop("_terminal_response_source", None) or {}
    from tars.agentic.context.iteration_input import _build_iteration_input
    from tars.agentic.context.response_chaining import (
        ChainResetReason,
        reset_response_chain_candidate,
        response_chaining_mode,
    )
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_execution_event(
        state, "terminal_repair", status="working",
        error_type=type(error).__name__, error_detail=str(error),
    )
    field_errors = error.details.get("errors") if issue == "invalid_terminal_fields" else None
    emit({"type": "progress", "text": "Correcting the terminal decision..." + (
        " " + json.dumps(field_errors, ensure_ascii=False) if field_errors else ""
    )})
    reset_response_chain_candidate(
        state, reason=ChainResetReason.PRIMARY_PROGRESS, mode=response_chaining_mode(),
    )
    scratch["_response_chaining_next_input"] = "full_replay"
    current = str(state.get("_current_user_text") or state.get("user_text") or "")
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
    elif issue == "answer_scope_work":
        correction = (
            "For an informational answer leave work_selection null, set review_scope_action "
            "to none and return a final decision; the inherited work stays where it is."
        )
    elif failed and resume_work:
        repair_context = content
        correction = (
            f"Rejected execution citations: {json.dumps(failures, ensure_ascii=True)}. "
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
        correction = (
            "The user authorized the whole outcome, not just the last experiment. "
            "If existing observations establish the requested root criteria, complete the root "
            "with those receipts and hand off. Otherwise continue feasible required work now. "
            "Additional confidence is not a requirement. A partial-source gap does not block the entire goal. "
            "Only stop as blocked when a source-linked hold scoped to root explains why "
            "all remaining work is gated. Offer the concrete unblocking action when useful; "
            "never weaken the success criteria or invent missing evidence."
        )
    elif issue == "missing_root_completion":
        repair_context = content
        correction = (
            f"You assessed root {error.details['root_id']} as delivered. At revision "
            f"{error.details['revision']}, bind its criteria {error.details['criteria']} to existing "
            "observations in work_selection, completing any finished children first. Do not run "
            "another benchmark to repair the record. If only the requested step is complete, "
            "report that narrower result and leave the root open. Do not downgrade a whole-goal request."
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
                                          "or implement the replacement. An experiment is not a design choice.",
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

    call = next((
        call for call in source.get("function_calls") or []
        if call["name"] == TERMINAL_TOOL_NAME and call["call_id"] and call["arguments"] == content
    ), None) if issue == "invalid_terminal_fields" else None
    if call is not None:
        # A rejected FinishTurn call gets its validation errors as its own result.
        return _build_iteration_input(state, current) + [{
            "type": "function_call", "call_id": call["call_id"],
            "name": TERMINAL_TOOL_NAME, "arguments": content,
        }, {
            "type": "function_call_output", "call_id": call["call_id"], "output": instruction,
        }]
    return _build_iteration_input(state, current) + [{
        "role": "assistant", "content": repair_context,
    }, {
        "role": "developer", "content": instruction,
    }]
