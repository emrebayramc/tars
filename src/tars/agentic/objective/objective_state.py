"""Serializable objective state and operations; deliberately independent of runtime dispatch."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(strict=True, min_length=1)]
Status = Literal["pending", "active", "blocked", "completed", "cancelled", "superseded"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Record):
    turn_id: Text
    call_id: Text | None = None


class Criterion(Record):
    id: Text
    description: Text
    evidence_kind: Literal["observation", "answer"] = "observation"


class Node(Record):
    id: Text
    parent_id: Text | None = None
    outcome: Text
    criteria: list[Criterion] = Field(min_length=1)
    required: bool = True
    status: Status = "pending"
    source: Source
    constraints: list[Text] = Field(default_factory=list)
    evidence_ids: list[Text] = Field(default_factory=list)
    completion_evidence: dict[str, list[Text]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_criteria(self) -> Node:
        ids = [item.id for item in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate criterion IDs")
        return self


class Interpretation(Record):
    id: Text
    source: Source
    user_text: Text
    status: Literal["pending", "needs_clarification", "applied"] = "pending"
    error_ref: Text | None = None


class Revision(Record):
    node_id: Text
    outcome: Text
    criteria: list[Criterion]
    constraints: list[Text] = Field(default_factory=list)


class RecordTurn(Record):
    kind: Literal["record_turn"] = "record_turn"
    interpretation_id: Text
    user_text: Text


class ResolveInterpretation(Record):
    kind: Literal["resolve_interpretation"] = "resolve_interpretation"
    interpretation_id: Text
    resolution: Literal["continuation", "correction", "needs_clarification"]
    revision: Revision | None = None
    error_ref: Text | None = None
    changes: list[Mutation] = Field(default_factory=list)
    superseded_interpretation_ids: list[Text] = Field(default_factory=list)


class ResolveNewObjective(Record):
    kind: Literal["resolve_new_objective"] = "resolve_new_objective"
    interpretation_id: Text
    root: Node
    superseded_interpretation_ids: list[Text] = Field(default_factory=list)


class CreateNode(Record):
    kind: Literal["create_node"] = "create_node"
    node: Node


class ChangeFocus(Record):
    kind: Literal["change_focus"] = "change_focus"
    root_id: Text
    active_node_id: Text | None = None


class ReviseNode(Record):
    kind: Literal["revise_node"] = "revise_node"
    revision: Revision


class AttachEvidence(Record):
    kind: Literal["attach_evidence"] = "attach_evidence"
    node_id: Text
    evidence_id: Text
    supersedes: Text | None = None


class TransitionNode(Record):
    kind: Literal["transition_node"] = "transition_node"
    node_id: Text
    status: Status
    reason: Text
    completion_evidence: dict[str, list[Text]] = Field(default_factory=dict)


class SelectChecklist(Record):
    kind: Literal["select_checklist"] = "select_checklist"
    root_id: Text
    node_ids: list[Text] = Field(default_factory=list)


class RecordConstraints(Record):
    """Journal source restrictions without revising a settled objective."""

    kind: Literal["record_constraints"] = "record_constraints"
    root_id: Text


class ChecklistSelection(Record):
    node_ids: list[Text] = Field(default_factory=list)
    revision: Annotated[int, Field(strict=True, ge=1)]


Mutation = Annotated[
    CreateNode | ChangeFocus | ReviseNode | AttachEvidence | TransitionNode
    | SelectChecklist | RecordConstraints,
    Field(discriminator="kind"),
]

SingleAction = Annotated[
    RecordTurn | ResolveInterpretation | ResolveNewObjective | Mutation,
    Field(discriminator="kind"),
]


class ChangeSet(Record):
    """Ordered actions on one isolated candidate, with one revision and receipt."""

    kind: Literal["change_set"] = "change_set"
    actions: list[SingleAction] = Field(min_length=1)


Action = Annotated[SingleAction | ChangeSet, Field(discriminator="kind")]
ResolveInterpretation.model_rebuild()



class Operation(Record):
    session_id: Text
    id: Text
    expected_revision: Annotated[int, Field(strict=True, ge=0)]
    source: Source
    action: Action
    intake_transition: dict[str, Any] | None = None


class Receipt(Record):
    operation: Operation
    revision: Annotated[int, Field(strict=True, ge=1)]
    affected_node_ids: list[Text] = Field(default_factory=list)


class ObjectiveState(Record):
    schema_version: Literal[1] = 1
    session_id: Text
    revision: Annotated[int, Field(strict=True, ge=0)] = 0
    focused_root_id: Text | None = None
    active_node_id: Text | None = None
    nodes: dict[str, Node] = Field(default_factory=dict)
    interpretations: dict[str, Interpretation] = Field(default_factory=dict)
    history: list[Receipt] = Field(default_factory=list)
    checklist_selections: dict[str, ChecklistSelection] = Field(default_factory=dict)

    def has_local_admission(self, turn_id: str) -> bool:
        return any(
            receipt.operation.source.turn_id == turn_id
            and receipt.operation.intake_transition is not None
            and (
                receipt.operation.intake_transition.get("primary_turn") is True
                or receipt.operation.intake_transition.get("local_step_verified") is True
                or receipt.operation.intake_transition.get("focused_resume_verified") is True
                or receipt.operation.intake_transition.get("independent_correction_verified") is True
            )
            for receipt in reversed(self.history)
        )

    def has_terminal_successor_admission(self, turn_id: str) -> bool:
        root = self.nodes.get(self.focused_root_id)
        if (root is None or root.status not in {"completed", "cancelled", "superseded"}
                or self.active_node_id is not None):
            return False
        intake = next((receipt.operation.intake_transition
                       for receipt in reversed(self.history)
                       if receipt.operation.source.turn_id == turn_id
                       and receipt.operation.source.call_id is None
                       and receipt.operation.intake_transition is not None), None)
        return intake is not None and intake.get("answer_only") is False

    def has_deferred_successor(self, turn_id: str) -> bool:
        latest = next(reversed(self.interpretations.values()), None)
        if (not isinstance(turn_id, str) or not turn_id or latest is None
                or latest.source.turn_id != turn_id or latest.status != "applied"
                or self.focused_root_id not in self.nodes
                or any(item.status == "pending" for item in self.interpretations.values())):
            return False
        for receipt in reversed(self.history):
            operation = receipt.operation
            if operation.source.turn_id != turn_id:
                continue
            transition = operation.intake_transition or {}
            if transition.get("tool_root_admission") is True:
                return False
            if operation.source.call_id is None:
                return transition.get("successor_deferred") is True
        return False

    @property
    def mutation_allowed(self) -> bool:
        unresolved = [item for item in self.interpretations.values() if item.status != "applied"]
        if not unresolved:
            return True
        if any(item.status == "pending" for item in unresolved):
            return False
        latest = next(reversed(self.interpretations.values()), None)
        return bool(latest and latest.status == "applied"
                    and (self.has_local_admission(latest.source.turn_id)
                         or self.has_terminal_successor_admission(latest.source.turn_id)))

    def mutation_allowed_for(self, operation: Operation) -> bool:
        if self.has_deferred_successor(operation.source.turn_id):
            transition = operation.intake_transition or {}
            return (transition.get("tool_root_admission") is True
                    and transition.get("tool_root_verified") is True)
        if self.mutation_allowed:
            return True
        latest = next(reversed(self.interpretations.values()), None)
        return bool(latest and latest.status == "applied"
                    and latest.source.turn_id == operation.source.turn_id
                    and operation.intake_transition is not None
                    and (
                        operation.intake_transition.get("local_step_verified") is True
                        or operation.intake_transition.get("primary_turn") is True
                    )
                    and all(item.status != "pending" for item in self.interpretations.values()))

    @model_validator(mode="after")
    def validate_tree(self) -> ObjectiveState:
        for key, node in self.nodes.items():
            if key != node.id:
                raise ValueError("node key does not match ID")
            seen = {key}
            parent_id = node.parent_id
            while parent_id is not None:
                if parent_id not in self.nodes or parent_id in seen:
                    raise ValueError("missing parent or cycle")
                seen.add(parent_id)
                parent_id = self.nodes[parent_id].parent_id
        for key, item in self.interpretations.items():
            if key != item.id:
                raise ValueError("interpretation key does not match ID")
        if self.focused_root_id is not None:
            root = self.nodes.get(self.focused_root_id)
            if root is None or root.parent_id is not None:
                raise ValueError("focus must reference a root")
        active = [node.id for node in self.nodes.values() if node.status == "active"]
        if active != ([] if self.active_node_id is None else [self.active_node_id]):
            raise ValueError("active status and pointer disagree")
        if self.active_node_id is not None:
            node = self.nodes[self.active_node_id]
            while node.parent_id is not None:
                node = self.nodes[node.parent_id]
            if node.id != self.focused_root_id:
                raise ValueError("active node is outside focused root")
        for root_id, selection in self.checklist_selections.items():
            root = self.nodes.get(root_id)
            if root is None or root.parent_id is not None:
                raise ValueError("checklist must reference a root")
            if selection.revision > self.revision:
                raise ValueError("checklist revision is ahead of state")
            if len(selection.node_ids) != len(set(selection.node_ids)):
                raise ValueError("duplicate checklist node IDs")
            for node_id in selection.node_ids:
                node = self.nodes.get(node_id)
                if node is None:
                    raise ValueError("unknown checklist node")
                while node.parent_id is not None:
                    node = self.nodes[node.parent_id]
                if node.id != root_id:
                    raise ValueError("checklist node is outside root")
        ids = [receipt.operation.id for receipt in self.history]
        revisions = [receipt.revision for receipt in self.history]
        if len(ids) != len(set(ids)) or revisions != list(range(1, self.revision + 1)):
            raise ValueError("invalid operation history")
        if any(receipt.operation.session_id != self.session_id for receipt in self.history):
            raise ValueError("history belongs to another session")
        return self
