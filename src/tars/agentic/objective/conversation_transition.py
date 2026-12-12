from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic.json_schema import SkipJsonSchema

from tars.runtime_context import turn_scratch

_log = logging.getLogger(__name__)

ConversationIntent = Literal[
    "continuation",
    "correction",
    "scope_change",
    "new_task",
    "uncertain",
    "unclassified",
]
ObjectiveUpdatePolicy = Literal["replace", "preserve_main"]
EvidenceRelation = Literal[
    "supports_primary",
    "supplements_primary",
    "contradicts_primary",
    "insufficient_for_attribution",
    "not_applicable",
]


class ConversationTransitionOut(BaseModel):
    intent: ConversationIntent = "unclassified"
    objective_update: ObjectiveUpdatePolicy = "replace"
    analysis_tracking: bool = False
    answer_only: bool = Field(
        default=False,
        description="The latest request asks for explanation, clarification, or a recommendation "
        "based on the prior answer, without execution or fresh verification.",
    )
    scope: str = Field(default="", max_length=500)
    resume_source_turn_uid: str = Field(default="", max_length=64)
    objective_source_turn_uid: str = Field(default="", max_length=64)
    objective_source_quote: str = Field(default="", max_length=1200)
    proposed_main_objective: str = Field(
        default="", max_length=600,
        description="The user-authorized overall outcome for a new or replacement objective. "
        "Do not copy a meta-instruction, denial, or merely the current step.",
    )
    primary_claim: str = Field(default="", max_length=1200)
    supporting_evidence_refs: list[str] = Field(default_factory=list)
    secondary_claims: list[str] = Field(default_factory=list)
    unresolved_attribution: list[str] = Field(default_factory=list)
    new_evidence_relation: EvidenceRelation = "not_applicable"
    response_constraints: list[str] = Field(default_factory=list)
    # Retained for existing checkpoints; local scope is verified independently.
    local_constraint_retire_candidates: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
    )
    partially_superseded_constraints: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
    )
    superseded_constraints: list[str] = Field(default_factory=list)
    superseded_constraint_refs: list[str] = Field(default_factory=list)
    superseded_mixed_constraint_refs: list[str] = Field(default_factory=list)
    reconciled_main_objective: str = Field(
        default="", max_length=600,
        description="Correction-only revision of the existing goal, removing reversed instructions "
        "embedded in its wording while retaining the goal and compatible requirements. "
        "Leave empty when objective wording needs no correction; never substitute a turn subtask.",
    )
    rationale: str = Field(default="", max_length=800)
    classification_failure: Literal["unavailable", "invalid_output", "rejected"] | None = None

    @field_validator("reconciled_main_objective")
    @classmethod
    def reject_blank_objective_rewrite(cls, value: str) -> str:
        # Reject invalid extraction before it can invalidate a confirmed typed decision.
        if value and not value.strip():
            raise ValueError("objective reconciliation cannot be whitespace-only")
        return value


class SemanticClassificationError(RuntimeError):
    """Inference/validation failure, not a semantic ambiguity decision."""

    def __init__(self, kind: str, detail: str = ""):
        self.kind = kind
        super().__init__(
            f"semantic classification failed: {kind}" + (f" ({detail})" if detail else "")
        )


def _bounded_strings(value: Any, *, items: int = 8, chars: int = 600) -> list[str]:
    if not isinstance(value, list):
        return []
    bounded: list[str] = []
    for item in value:
        text = " ".join(str(item or "").split())
        if text:
            bounded.append(text[:chars])
        if len(bounded) >= items:
            break
    return bounded


def active_constraint_texts(state: dict[str, Any] | None) -> list[str]:
    """Return exact active instructions so classifier removals can be verified."""
    ledger = (state or {}).get("_canonical_constraints")
    if not isinstance(ledger, list):
        return []
    entries = []
    for entry in ledger:
        if isinstance(entry, str):
            entries.append(entry)
        elif isinstance(entry, dict) and entry.get("status") == "active":
            entries.extend(entry.get("constraints") or [])
    return list(dict.fromkeys(
        text.strip() for text in entries if isinstance(text, str) and text.strip()
    ))


def active_constraint_refs(state: dict[str, Any] | None) -> dict[str, str]:
    """Content-derived IDs survive ledger revisions and support legacy text-only entries."""
    return {
        "constraint:" + hashlib.sha256(text.encode("utf-8")).hexdigest(): text
        for text in active_constraint_texts(state)
    }


def validate_conversation_transition(
    transition: ConversationTransitionOut,
    state: dict[str, Any] | None,
) -> None:
    """Validate enum consistency without making a semantic intent decision."""

    # Only committed scope reconciliation may mark an instruction as partial.
    transition.partially_superseded_constraints = []
    if transition.intent in {"continuation", "correction"}:
        if transition.objective_update != "preserve_main":
            raise ValueError("continuation/correction must preserve the main objective")
    elif transition.intent in {"scope_change", "new_task"}:
        if transition.objective_update != "replace":
            raise ValueError("scope change/new task must replace the main objective")
    elif transition.intent in {"uncertain", "unclassified"}:
        transition.objective_update = (
            "preserve_main" if (state or {}).get("main_objective") else "replace"
        )

    if not set(transition.superseded_mixed_constraint_refs).issubset(
        transition.superseded_constraint_refs
    ):
        raise ValueError("mixed supersessions must identify superseded constraints")
    if transition.superseded_constraints or transition.superseded_constraint_refs:
        if transition.intent != "correction":
            raise ValueError("only corrections can supersede individual constraints")
        active = set(active_constraint_texts(state))
        if any(text not in active for text in transition.superseded_constraints):
            raise ValueError("superseded constraints must exactly reference active instructions")
        refs = active_constraint_refs(state)
        if any(ref not in refs for ref in transition.superseded_constraint_refs):
            raise ValueError("superseded constraint refs must identify active instructions")

    if transition.reconciled_main_objective and transition.intent != "correction":
        raise ValueError("objective reconciliation requires a correction")
    if transition.proposed_main_objective and transition.intent not in {
        "new_task", "scope_change", "continuation",
    }:
        raise ValueError("new objective requires a new task, scope change, or continuation")

    prior = (state or {}).get("_conversation_transition")
    prior_primary = prior.get("primary_claim") if isinstance(prior, dict) else ""
    carries_analysis = transition.analysis_tracking and transition.intent in {
        "continuation",
        "correction",
        "uncertain",
    }
    if prior_primary and carries_analysis and not transition.primary_claim.strip():
        raise ValueError("analysis transition omitted the established primary claim")


def persist_conversation_transition(
    state: dict[str, Any],
    transition: ConversationTransitionOut,
    *,
    user_text: str,
    evidence_fingerprint: str,
) -> None:
    state["_semantic_transition"] = {
        "turn_id": state.get("_current_turn_id"),
        "user_text": user_text,
        "conversation_transition": transition.model_dump(),
    }
    if transition.intent in {"unclassified", "uncertain"}:
        state["_conversation_transition_error"] = transition.rationale
        return

    state.pop("_conversation_transition_error", None)
    turn_id = state.get("_current_turn_id")
    state["_conversation_transition"] = {
        "turn_id": turn_id if isinstance(turn_id, int) else None,
        "scope": transition.scope,
        "resume_source_turn_uid": transition.resume_source_turn_uid,
        "objective_source_turn_uid": transition.objective_source_turn_uid,
        "objective_source_quote": transition.objective_source_quote,
        "proposed_main_objective": transition.proposed_main_objective,
        "primary_claim": transition.primary_claim,
        "supporting_evidence_refs": _bounded_strings(transition.supporting_evidence_refs),
        "secondary_claims": _bounded_strings(transition.secondary_claims),
        "unresolved_attribution": _bounded_strings(transition.unresolved_attribution),
        "last_transition": transition.intent,
        "objective_update": transition.objective_update,
        "analysis_tracking": transition.analysis_tracking,
        "new_evidence_relation": transition.new_evidence_relation,
        "response_constraints": _bounded_strings(transition.response_constraints),
        "partially_superseded_constraints": _bounded_strings(
            transition.partially_superseded_constraints,
        ),
        "superseded_constraints": transition.superseded_constraints,
        "superseded_constraint_refs": transition.superseded_constraint_refs,
        "superseded_mixed_constraint_refs": transition.superseded_mixed_constraint_refs,
        "reconciled_main_objective": transition.reconciled_main_objective,
        "rationale": transition.rationale,
        "source_user_text": user_text[:2000],
        "evidence_fingerprint": evidence_fingerprint,
    }
    if isinstance(turn_id, int):
        history = state.get("history")
        if isinstance(history, list):
            for message in reversed(history):
                if (
                    not isinstance(message, dict)
                    or message.get("turn_id") != turn_id
                    or message.get("role") != "user"
                ):
                    continue
                if transition.intent == "continuation":
                    message["continuation_only"] = True
                else:
                    message.pop("continuation_only", None)
                break


def transition_for_current_user(
    state: dict[str, Any], user_text: str
) -> ConversationTransitionOut | None:
    cached = state.get("_semantic_transition")
    if not (
        isinstance(cached, dict)
        and cached.get("user_text") == user_text
        and cached.get("turn_id") == state.get("_current_turn_id")
    ):
        return None
    raw = cached.get("conversation_transition")
    if not isinstance(raw, dict):
        return None
    try:
        return ConversationTransitionOut.model_validate(raw)
    except ValidationError as exc:
        # A transition persisted by an older schema no longer validates; treat it as unclassified.
        _log.warning("ignoring persisted conversation transition for turn %s: %s", state.get("_current_turn_id"), exc)
        return None


def answer_only_for_current_user(state: dict[str, Any], user_text: str) -> bool:
    transition = transition_for_current_user(state, user_text)
    if turn_scratch(state).get("_answer_only_tools_requested") == state.get("_current_turn_id"):
        return False
    if transition is not None and transition.answer_only:
        return True
    turn_uid = state.get("_current_turn_uid")
    if (not isinstance(turn_uid, str) or not turn_uid
            or state.get("_objective_answer_only_pending_turn_uid") != turn_uid):
        return False
    records = [entry for entry in state.get("history", [])
               if isinstance(entry, dict) and entry.get("role") == "user"
               and entry.get("turn_uid") == turn_uid]
    return len(records) == 1 and records[0].get("content") == user_text


def transition_preserves_main_objective(state: dict[str, Any], user_text: str) -> bool:
    transition = transition_for_current_user(state, user_text)
    return bool(transition and transition.objective_update == "preserve_main")


def transition_is_continuation(state: dict[str, Any] | None, user_text: str) -> bool:
    if not isinstance(state, dict):
        return False
    transition = transition_for_current_user(state, user_text)
    return bool(transition and transition.intent == "continuation")


def transition_intent_for_current_user(state: dict[str, Any], user_text: str) -> str:
    transition = transition_for_current_user(state, user_text)
    return transition.intent if transition else "unclassified"


def format_conversation_transition_instruction(
    state: dict[str, Any], user_text: str
) -> str:
    transition = transition_for_current_user(state, user_text)
    if transition is None:
        return ""
    if (state.get("_current_turn_uid") is not None
            and state.get("_objective_successor_committed_turn_uid")
            == state.get("_current_turn_uid")):
        return (
            "\n<conversation_transition priority='HIGH'>\n"
            "This turn committed a successor objective. Follow the committed Objective Tree; "
            "the pre-commit continuation classification no longer describes its focus.\n"
            "</conversation_transition>"
        )
    from tars.agentic.objective.objective_compatibility import tree_enabled

    if answer_only_for_current_user(state, user_text) or (
        tree_enabled(state) and transition.answer_only
    ):
        return (
            "\n<conversation_transition priority='HIGH'>\n"
            "Answer the latest follow-up directly. If the user intent and verified sources "
            "show that the overall goal is stale, reconcile that root; otherwise preserve it. "
            "Do not resume an older step or treat its unfinished status as this turn's task.\n"
            "</conversation_transition>"
        )
    payload = transition.model_dump()
    if not transition.partially_superseded_constraints:
        payload.pop("partially_superseded_constraints", None)
    partial_guidance = (
        "Partially superseded constraints retain source text whose applicable parts were "
        "not separated. Preserve still-applicable safeguards and requested work; treat "
        "only superseded portions as earlier context. "
        if transition.partially_superseded_constraints else ""
    )
    return (
        "\n<conversation_transition priority='HIGH'>\n"
        "This classification is a routing hint, not authority over the latest user intent "
        "or the committed tree. The latest request determines the current stage; check "
        "this turn's classified scope against it before acting. The root describes the "
        "eventual outcome. Reconcile a stale root "
        "through the visible tree tool even if the hint says preserve_main, and revise a "
        "stale focused step before executing. Keep compatible user constraints, but do not "
        "treat work the user deferred to a later stage as an input required now. Do not "
        "ask for later-stage inputs or claim the current stage is done without evidence. "
        "If intent is unclassified, treat the latest request as a new objective and state "
        "the evidence limitations rather than inferring continuity from keywords.\n"
        f"{partial_guidance}"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n"
        "</conversation_transition>"
    )
