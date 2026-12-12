"""Commit the primary model's final work decisions through the normal tree journal."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from tars.agentic.objective.objective_state import Record
from tars.agentic.objective.objective_tool_contract import (
    MAX_WORK_COMPLETIONS,
    Description,
    Identifier,
    ToolCriterion,
)


class CriterionObservation(Record):
    criterion_id: Identifier
    evidence_kind: Literal["observation", "answer"] = "observation"
    source_call_ids: list[Identifier] = Field(
        max_length=16,
        description="Receipts that prove the criterion, not just an upstream step. "
        "For Shell, cite the successful call, not a failed predecessor. "
        "Use [] with evidence_kind=answer only when the final answer delivers this criterion.",
    )

    @model_validator(mode="after")
    def evidence_matches_kind(self):
        if ((self.evidence_kind == "answer" and self.source_call_ids)
                or (self.evidence_kind == "observation" and not self.source_call_ids)):
            raise ValueError("answer evidence needs no call IDs; observations need call IDs")
        return self


class WorkCompletion(Record):
    node_id: Identifier | None = Field(
        description="Use null for the active step at expected_revision. Supply an exact node ID "
        "only to complete a different step or the root.",
    )
    reason: Description
    observations: list[CriterionObservation] = Field(min_length=1, max_length=16)


class CreateNextWork(Record):
    kind: Literal["create"]
    node_id: Identifier
    outcome: Description
    criteria: list[ToolCriterion] = Field(
        min_length=1, max_length=16,
        description="At least one concrete acceptance criterion for new work. "
        "Use next_work=null, not an empty placeholder, when no next step is selected.",
    )


class SelectNextWork(Record):
    kind: Literal["select"]
    node_id: Identifier


NextWork = Annotated[CreateNextWork | SelectNextWork, Field(discriminator="kind")]


class TerminalWorkSelection(Record):
    expected_revision: int = Field(
        ge=0, strict=True, description="For work changes, use the same committed revision as "
        "constraint_selection. Ignored when completions=[] and next_work=null.",
    )
    completions: list[WorkCompletion] = Field(
        default_factory=list, max_length=MAX_WORK_COMPLETIONS,
        description="Only milestones completed by the cited observations. "
        "An empty list with next_work=null leaves work unchanged.",
    )
    next_work: NextWork | None = Field(
        default=None,
        description="Select real remaining work, or null to leave completed work settled. "
        "No dummy successor is needed to complete the current request.",
    )


def work_selection_schema():
    from tars.agentic.primary.primary_terminal_constraints import nullable_record_schema

    return nullable_record_schema(TerminalWorkSelection)


def completion_node_id(completion, selection, tree):
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

    if completion.node_id is not None:
        return completion.node_id
    if tree.revision != selection.expected_revision:
        raise ObjectiveRuntimeError("revision_conflict", "terminal work revision changed")
    if tree.active_node_id is None:
        raise ObjectiveRuntimeError("no_active_objective", "no active step to complete")
    return tree.active_node_id


def work_selection_actions(selection, tree):
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

    actions = []
    for completion in selection.completions:
        node_id = completion_node_id(completion, selection, tree)
        evidence = {
            item.criterion_id: item.source_call_ids for item in completion.observations
        }
        if len(evidence) != len(completion.observations):
            raise ObjectiveRuntimeError("invalid_acceptance", "criterion observations must be unique")
        node = tree.nodes.get(node_id)
        if node is not None:
            answer_ids = {
                item.criterion_id for item in completion.observations
                if item.evidence_kind == "answer"
            }
            if answer_ids and any(
                criterion.id in answer_ids and criterion.evidence_kind != "answer"
                for criterion in node.criteria
            ):
                actions.append({
                    "kind": "revise_node", "node_id": node.id,
                    "outcome": node.outcome,
                    "criteria": [
                        {**criterion.model_dump(), "evidence_kind": "answer"}
                        if criterion.id in answer_ids else criterion.model_dump()
                        for criterion in node.criteria
                    ],
                    "reason": "The final answer is the requested deliverable for these criteria.",
                })
        actions.append({
            "kind": "complete_node", "node_id": node_id,
            "reason": completion.reason, "evidence_by_criterion": evidence,
        })
    following = selection.next_work
    if following is not None:
        if isinstance(following, CreateNextWork):
            actions.append({
                "kind": "create_node", "id": following.node_id,
                "parent_id": tree.focused_root_id, "outcome": following.outcome,
                "criteria": [item.model_dump() for item in following.criteria], "required": False,
            })
        actions.append({
            "kind": "change_focus", "root_id": tree.focused_root_id,
            "active_node_id": following.node_id,
        })
    return actions
