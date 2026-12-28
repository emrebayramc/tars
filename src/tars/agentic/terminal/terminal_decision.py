"""The primary agent explicitly chooses whether its current work has ended."""
from __future__ import annotations

import json
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from tars.agentic.objective.objective_work_view import ObjectiveContractError
from tars.agentic.primary.primary_terminal_constraints import TerminalConstraintSelection
from tars.agentic.primary.primary_terminal_work import TerminalWorkSelection
from tars.agentic.pull_requests.delivery_context import DeliveryAssessment
from tars.runtime_context import turn_scratch
from tars.turn_status import TerminalStatus


class TerminalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    answer: str
    status: TerminalStatus
    execution_scope: Literal["answer", "step", "goal"] = "step"
    follow_up_requested: bool = False
    next_action: str = ""
    no_next_action_reason: str = ""
    no_next_action_scope: Literal["current_step", "root", "user_limit"] | None = None
    next_action_prerequisite: str = ""
    next_action_kind: Literal["execute", "wait", "input", "approval", "none"] = "none"
    next_action_scope: Literal["continuation", "correction", "new_goal"] = "continuation"
    next_action_basis: Literal["required_work", "additional_confidence", "behavior_change"] | None = None
    blocker_call_id: str = ""
    constraint_selection: TerminalConstraintSelection | None = None
    work_selection: TerminalWorkSelection | None = None
    review_scope_action: Literal["none", "end"] = "none"
    delivery_assessment: DeliveryAssessment | None = None

    @model_validator(mode="after")
    def validate_action(self):
        # Report every structural disagreement at once so one repair can fix them all.
        problems = []
        if bool(self.next_action.strip()) != (self.next_action_kind != "none"):
            problems.append(
                f"next_action is {self.next_action!r} with next_action_kind {self.next_action_kind!r}; "
                "next_action must be \"\" exactly when next_action_kind is \"none\""
            )
        if self.next_action_basis is not None and self.next_action_kind != "execute" and not (
            self.next_action_basis == "behavior_change" and self.next_action_kind == "input"
        ):
            problems.append(
                f"next_action_basis is {self.next_action_basis!r} with next_action_kind "
                f"{self.next_action_kind!r}; only execute (or input with behavior_change) has a basis, "
                "otherwise use null"
            )
        if self.no_next_action_reason.strip() and (
            self.next_action_kind != "none" or self.status == "working"
        ):
            problems.append("no-action reason requires a final decision without an action")
        if self.no_next_action_scope is not None and not self.no_next_action_reason.strip():
            problems.append("no-action scope requires a reason")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def no_action_note(self):
        reason = self.no_next_action_reason.strip()
        if not reason:
            return ""
        step_only = self.no_next_action_scope == "current_step" or (
            self.no_next_action_scope is None and self.execution_scope == "step"
        )
        if self.status == "completed" and (step_only or self.no_next_action_scope == "user_limit"):
            return ""  # A finished answer has nothing left to explain.
        if step_only:
            return "No next action for this step: " + reason
        if self.no_next_action_scope == "user_limit":
            return "No follow-up proposed: " + reason
        if (self.no_next_action_scope == "root" and self.delivery_assessment is not None
                and self.delivery_assessment.status == "blocked"):
            return "Objective blocked: " + reason
        return "No next action available: " + reason

    def render(self, *, include_next_action=True):
        answer = self.answer.strip()
        if not answer:
            raise ValueError("terminal decision has no answer")
        action = self.next_action.strip()
        if include_next_action and action and self.next_action_kind != "none":
            return answer + "\n\nNext action: " + action
        if include_next_action and (note := self.no_action_note()):
            return answer + "\n\n" + note
        return answer


def terminal_decision(content):
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "status" not in data:
        return None
    try:
        decision = TerminalDecision.model_validate(data)
    except ValidationError as error:
        # Field errors are typed and repairable once in the same visible turn.
        raise ObjectiveContractError(
            "invalid_acceptance", "terminal decision fields failed validation",
            issue="invalid_terminal_fields",
            errors=json.loads(error.json(include_url=False, include_context=False, include_input=False)),
        ) from error
    # Repairable contract check: the model can reissue the same answer with a
    # corrected action or no-action reason, not a hard schema ValidationError.
    # A completed answer can make the requested offer in its own text.
    reason_required = decision.status not in {"working", "completed"} and decision.follow_up_requested
    if decision.next_action_kind == "none" and reason_required and (
        not decision.no_next_action_reason.strip() or decision.no_next_action_scope == "user_limit"
    ):
        raise ObjectiveContractError(
            "invalid_acceptance",
            "requested follow-up needs an action or a reason it is unavailable",
            issue="missing_follow_up_reason",
        )
    return decision


def terminal_answer(content: str) -> str:
    """Read answer text without interpreting completion or applying control updates."""
    text = content.strip()
    if not text:
        raise ValueError("terminal response was empty")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(data, dict) or "answer" not in data:
        return text
    answer = data.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("terminal response had no answer")
    return answer.strip()


def continuation_for_working(content, state, emit):
    decision = terminal_decision(content)
    if decision is not None and not decision.answer.strip():
        raise ObjectiveContractError("invalid_acceptance", "the answer is empty", issue="missing_answer")
    if decision is None or decision.status != "working":
        return None
    scratch = turn_scratch(state)
    if scratch.get("_terminal_control_repair_only") and not scratch.get("_terminal_repair_was_working"):
        raise ObjectiveContractError(
            "invalid_acceptance", "terminal repair requires a final decision",
            issue="nonfinal_terminal_repair",
        )
    repair_source = scratch.get("_citation_repair_source")
    if repair_source is not None and decision.answer.strip() != repair_source["answer"]:
        raise ValueError("citation repair must preserve the original answer")
    from tars.agentic.primary.primary_terminal_contract import commit_terminal_contract

    commit_terminal_contract(decision, state)
    from tars.agentic.pull_requests.delivery_records import record_delivery_assessment

    record_delivery_assessment(state, decision.delivery_assessment)
    if decision.review_scope_action == "end":
        from tars.agentic.pull_requests.pr_review_profile import end_review_scope

        end_review_scope(state, review_finished=True)
    if scratch.pop("_terminal_repair_was_working", False):
        scratch.pop("_completion_rejection_used", None)
        scratch.pop("_citation_repair_source", None)
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_execution_event(state, "working", status="working")
    emit({
        "type": "commentary_delta",
        "id": str(uuid4()),
        "text": decision.render(include_next_action=False),
    })
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if (primary_scope_for_state(state) and decision.delivery_assessment is not None
          and decision.delivery_assessment.status == "in_progress"):
        focus = (
            "Your current user request record's delivery_context carries your stated remaining "
            "gap. Continue its smallest executable part with tools, reassess it against "
            "new evidence, and finish the selected deliverable when verified. Do not "
            "turn adjacent possibilities into prerequisites. "
        )
    else:
        focus = "Continue the authorized work using tools. "
    return continued_terminal_input(
        state, decision.render(include_next_action=False),
        "You marked this request as still working. " + focus
        + "Use completed, needs_input, or blocked only when that accurately "
        "describes the outcome.",
    )


def continued_terminal_input(state, answer, instruction):
    from tars.agentic.context.iteration_input import _build_iteration_input
    from tars.agentic.context.response_chaining import (
        ChainResetReason,
        reset_response_chain_candidate,
        response_chaining_mode,
    )

    reset_response_chain_candidate(
        state, reason=ChainResetReason.PRIMARY_PROGRESS, mode=response_chaining_mode(),
    )
    scratch = turn_scratch(state)
    scratch.pop("_terminal_control_repair_only", None)
    scratch.pop("_terminal_proposal_repair", None)
    scratch.pop("_completion_citation_repair", None)
    scratch["_response_chaining_next_input"] = "full_replay"
    current = str(state.get("_current_user_text") or state.get("user_text") or "")
    return _build_iteration_input(state, current) + [{
        "role": "assistant", "content": answer,
    }, {
        "role": "developer", "content": instruction,
    }]
