"""Source-linked, model-declared delivery records; never acceptance or permission."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tars.runtime_context import turn_scratch


class DeliveryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EvidenceHold(DeliveryRecord):
    case_id: str
    status: Literal["held", "resolved"]
    scope: Literal["case", "root"] = Field(
        default="case",
        description="case blocks one path; root blocks all remaining authorized work.",
    )
    required_observation: str
    sources_checked: list[str]
    coverage: str
    unblock_condition: str
    source_call_ids: list[str]


class WorkingContext(DeliveryRecord):
    name: str
    access_method: str
    artifacts: list[str]
    source_call_ids: list[str]


class ProgressCount(DeliveryRecord):
    name: str
    value: int | None
    source_call_ids: list[str]


class DecisionOutcome(DeliveryRecord):
    changes_decision: bool = Field(
        description="True if this result advances a root criterion, resolves a prerequisite, or changes delivery.",
    )
    decision: str = Field(
        description="Resulting root decision (repeat current_decision when changes_decision is false).",
    )


class DecisionImpact(DeliveryRecord):
    root_criterion_id: str = Field(description="Existing criterion ID on the focused root.")
    decision_at_stake: str = Field(description="Unmet requirement and decision this action could change.")
    if_supports: DecisionOutcome = Field(description="Root decision on a favorable result.")
    if_not: DecisionOutcome = Field(description="Root decision on an unfavorable result.")


class DeliveryAssessment(DeliveryRecord):
    deliverable: str
    status: Literal["in_progress", "delivered", "blocked", "not_applicable"]
    remaining: str = Field(description="Unmet requirements (put optional caveats in answer).")
    current_decision: str = Field(description="Cumulative root decision supported so far.")
    next_action_impact: DecisionImpact | None = Field(
        default=None,
        description="Required for executable next work on this goal; null otherwise.",
    )
    holds: list[EvidenceHold] = Field(default_factory=list)
    working_context: list[WorkingContext] = Field(default_factory=list)
    counts: list[ProgressCount] = Field(default_factory=list)


def root_identity(state):
    return (state.get("_primary_turn_scope") or {}).get("delivery_root_turn_uid") or state.get(
        "_current_turn_uid"
    )


def latest_delivery(state):
    root = root_identity(state)
    for turn in reversed(state.get("turns") or []):
        assessment = (turn.get("extras") or {}).get("delivery_assessment")
        if isinstance(assessment, dict) and assessment.get("root_turn_uid") == root:
            return assessment
    return {}


def _evidence_ids(state, root):
    turns = state.get("turns") or []
    related = set()
    for turn in turns:
        assessment = (turn.get("extras") or {}).get("delivery_assessment") or {}
        if turn.get("turn_uid") == root or assessment.get("root_turn_uid") == root:
            related.add(str(turn.get("turn_id")))
    chain = {
        entry["call_id"] for entry in state.get("_turn_function_chain") or []
        if isinstance(entry, dict) and entry.get("call_id") and "output" in entry
    }
    inherited = set(turn_scratch(state).get("_inherited_tool_call_ids") or [])
    inherited.update(entry["call_id"] for entry in state.get("_turn_function_chain") or []
                     if entry.get("inherited") and entry.get("call_id"))
    nonexecuted = {
        entry["call_id"] for entry in state.get("_turn_function_chain") or []
        if entry.get("execution_status") == "not_executed" and entry.get("call_id")
    }
    retained = {
        entry["call_id"]
        for tid, entries in (state.get("_tool_evidence_by_turn") or {}).items()
        if str(tid) in related
        for entry in entries
        if isinstance(entry, dict) and entry.get("call_id") and "output" in entry
    }
    return retained | chain, chain - inherited - nonexecuted


def has_root_stop_evidence(state, assessment):
    retained, _ = _evidence_ids(state, root_identity(state))
    records = _merged_delivery_records(state, assessment)
    declared = {hold.case_id for hold in assessment.holds if hold.scope == "root"}
    return any(
        hold["status"] == "held" and hold["required_observation"].strip() and hold["unblock_condition"].strip()
        and hold.get("scope") == "root" and hold["case_id"] in declared
        and hold["sources_checked"] and hold["coverage"].strip()
        and hold["source_call_ids"] and set(hold["source_call_ids"]) <= retained
        for hold in records["holds"]
    )


def _merged_delivery_records(state, assessment, *, stamp=None):
    from tars.agentic.evidence.tool_evidence_ref import EVIDENCE_REF_PREFIX, resolve_tool_evidence_refs

    root = root_identity(state)
    prior = latest_delivery(state)
    retained, current = _evidence_ids(state, root)
    record = assessment.model_dump()
    rejected = []
    fields = (("holds", "case_id"), ("working_context", "name"), ("counts", "name"))
    aliases = resolve_tool_evidence_refs(state, {
        ref for field, _ in fields for source in (prior, record)
        for item in source.get(field) or [] for ref in item.get("source_call_ids") or []
        if ref.startswith(EVIDENCE_REF_PREFIX)
    })
    for field, identity in fields:
        merged = {}
        for old in prior.get(field) or []:
            item = deepcopy(old)
            ids = item.get("source_call_ids") or []
            if any(ref in aliases for ref in ids):
                item["source_call_ids"] = [aliases.get(ref, ref) for ref in ids]
                item["source_linked"] = set(item["source_call_ids"]) <= retained
            merged[item[identity]] = item
        for item in record[field]:
            item["source_call_ids"] = list(dict.fromkeys(aliases.get(ref, ref) for ref in item["source_call_ids"]))
            refs = set(item["source_call_ids"])
            previous = merged.get(item[identity], {})
            if previous and all(previous.get(key) == value for key, value in item.items()):
                continue
            item["source_linked"] = bool(refs) and refs <= retained
            if stamp is not None:
                item["recorded_at"] = stamp
            if field == "holds" and item["status"] == "resolved":
                fresh = (refs & current) - set(previous.get("source_call_ids") or [])
                if not item["source_linked"] or not fresh:
                    rejected.append(item["case_id"])
                    continue
            merged.pop(item[identity], None)
            merged[item[identity]] = item
        record[field] = list(merged.values())
    record["unapplied_resolutions"] = rejected
    return record


def record_delivery_assessment(state, assessment):
    if assessment is None:
        return
    turn = next((turn for turn in reversed(state.get("turns") or []) if (
        turn.get("turn_uid"), turn.get("turn_id")
    ) == (state.get("_current_turn_uid"), state.get("_current_turn_id"))), None)
    if turn is None:
        return
    stamp = datetime.now(UTC).isoformat()
    record = {
        **_merged_delivery_records(state, assessment, stamp=stamp), "source": "primary_agent",
        "turn_uid": turn["turn_uid"], "root_turn_uid": root_identity(state), "recorded_at": stamp,
        "evidence_count_at_record": len(
            (state.get("_tool_evidence_by_turn") or {}).get(str(turn["turn_id"])) or []
        ),
    }
    extras = turn.setdefault("extras", {})
    extras["delivery_assessment"] = record
    extras.setdefault("delivery_assessment_history", []).append(deepcopy(record))


def delivery_record_page(state, offset=0, limit=8):
    assessment = latest_delivery(state)
    records = [
        {"kind": field, **item}
        for field in ("holds", "working_context", "counts")
        for item in assessment.get(field) or []
    ]
    page = records[offset:offset + limit]
    return {
        "root_turn_uid": root_identity(state), "total": len(records), "items": page,
        "assessment": {
            field: assessment[field]
            for field in (
                "turn_uid", "recorded_at", "deliverable", "status", "remaining",
                "current_decision", "next_action_impact",
            )
            if field in assessment
        },
        "next_offset": offset + len(page) if offset + len(page) < len(records) else None,
        "interpretation": "Model-declared; source linkage is not verification or approval.",
    }


def delivery_working_set(state):
    from tars.agentic.pull_requests.delivery_projection import recent_records

    assessment = latest_delivery(state)
    if not assessment:
        return None
    held = [item for item in assessment["holds"] if item["status"] == "held"]
    current_decision = str(assessment.get("current_decision") or "")
    return {
        "root_turn_uid": assessment["root_turn_uid"],
        "current_decision": current_decision[:400],
        "current_decision_omitted_chars": max(0, len(current_decision) - 400),
        "held_cases": len(held),
        "recent_holds": recent_records(assessment, "holds", 4, status="held"),
        "recent_working_context": recent_records(assessment, "working_context", 2),
        "recent_counts": recent_records(assessment, "counts", 8),
        "unapplied_resolution_count": len(assessment.get("unapplied_resolutions", [])),
        "unapplied_resolution_labels": [
            label[:120] for label in assessment.get("unapplied_resolutions", [])[-8:]
        ],
        "total_records": sum(len(assessment[field]) for field in ("holds", "working_context", "counts")),
        "retrieval": (
            "ListObjectiveWork(scope=delivery) returns the full latest assessment "
            "and pages all records."
        ),
        "interpretation": (
            "Model-declared, not verified success, current access, or authorization. "
            "Reuse source-linked context when applicable; reobserve changed state. "
            "A held case needs a distinct source or changed evidence, not repeated searches. "
            "The latest user may explicitly request revisiting it."
        ),
    }
