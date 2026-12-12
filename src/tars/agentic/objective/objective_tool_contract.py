"""Restricted model contract for revision-checked Objective Tree controls."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    Node,
    Operation,
    Record,
    ReviseNode,
    Revision,
    SelectChecklist,
    Source,
    TransitionNode,
)

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=160)]
Description = Annotated[str, Field(strict=True, min_length=1, max_length=1000)]
RetirementReason = Annotated[str, Field(strict=True, max_length=1000)]
MAX_WORK_COMPLETIONS = 16
# A terminal decision may also declare restrictions and create/focus its next work.
MAX_TREE_ACTIONS = 2 * MAX_WORK_COMPLETIONS + 3


class ToolCriterion(Record):
    id: Identifier
    description: Description
    evidence_kind: Literal["observation", "answer"] = Field(
        default="observation",
        description="Use answer only when the answer itself is the requested deliverable. "
        "Workspace changes and external outcomes require observed tool results.",
    )


class CreateChild(Record):
    kind: Literal["create_node"]
    id: Identifier
    parent_id: Identifier
    outcome: Description
    criteria: list[ToolCriterion] = Field(min_length=1, max_length=16)
    required: bool = True
    constraints: list[Description] = Field(default_factory=list, max_length=16)


class CreateRoot(Record):
    kind: Literal["create_root"]
    id: Identifier
    outcome: Description
    criteria: list[ToolCriterion] = Field(min_length=1, max_length=16)
    constraints: list[Description] = Field(default_factory=list, max_length=16)


class ReconcileRoot(Record):
    kind: Literal["reconcile_root"]
    root_id: Identifier
    outcome: Description
    criteria: list[ToolCriterion] | None = Field(default=None, min_length=1, max_length=16)
    source_quote: Description | None = Field(
        default=None, description="Optional exact current user quote; use reason for history-based repair.",
    )
    reason: Description | None = Field(
        default=None, description="Explain the stale interpretation using the user's request history.",
    )


class ReviseWork(Record):
    kind: Literal["revise_node"]
    node_id: Identifier
    outcome: Description
    criteria: list[ToolCriterion] = Field(min_length=1, max_length=16)
    reason: Description


class Focus(Record):
    kind: Literal["change_focus"]
    root_id: Identifier
    active_node_id: Identifier | None = None


class RepairChildConstraints(Record):
    kind: Literal["repair_child_constraints"]
    node_id: Identifier
    constraints: list[Description] = Field(default_factory=list, max_length=16)


class SourceRestriction(Record):
    source_id: Identifier = Field(
        description="current, prior:<index>, or an exact projected user-source ID.",
    )
    source_quote: Description = Field(
        description="Verbatim restriction text from source_id (whitespace may differ), not a paraphrase or "
        "approval proposal. current refers to the actual user message; exclude work steps.",
    )
    scope: Literal["session", "objective", "turn"] = Field(
        description="New limits from selected_proposal or unverified sources use turn. "
        "Objective/session scope needs a direct user source or a current direct "
        "scope_source_quote. Do not redeclare unchanged retained restrictions.",
    )
    scope_source_quote: Description | None = Field(
        default=None,
        description="Optional exact quote from the declared direct user source. Widening a "
        "recorded lifetime, reinstating a retired restriction, or applying a historical "
        "restriction to a successor requires a current direct user quote.",
    )


class SetUserConstraints(Record):
    kind: Literal["set_user_constraints"] = Field(
        description="Record or correct restrictions, optionally with goal and work changes.",
    )
    constraints: list[SourceRestriction] = Field(default_factory=list, max_length=16)
    retired_constraint_ids: list[Identifier] = Field(default_factory=list, max_length=32)
    retirement_quote: Description | None = Field(
        default=None, description="Optional exact current user quote; use retirement_reason for self-correction.",
    )
    retirement_reason: RetirementReason | None = Field(
        default=None,
        description="Leave blank or null when no reason applies. Without a verified quote, "
        "retirement requires a nonblank reason explaining why the listed restrictions were "
        "misinterpreted, expired, or superseded. "
        "You judge applicability from user history; preserve independent user limits. "
        "This repairs planning state, not execution policy or tool approvals.",
    )


class RefreshDeliverySha(Record):
    kind: Literal["refresh_delivery_sha"]
    node_id: Identifier
    criterion_id: Identifier
    old_sha: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    new_sha: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    evidence_call_id: Identifier


class Transition(Record):
    kind: Literal["transition_node"]
    node_id: Identifier
    status: Literal["pending", "active", "blocked"]
    reason: Description


class RetireChild(Record):
    kind: Literal["retire_node"]
    node_id: Identifier
    source_quote: Description | None = Field(
        default=None, description="Optional exact current user quote; use reason for history-based repair.",
    )
    reason: Description | None = Field(
        default=None, description="Why this unfinished step is obsolete; preserve independent work.",
    )


class Checklist(Record):
    kind: Literal["select_checklist"]
    root_id: Identifier
    node_ids: list[Identifier] = Field(default_factory=list, max_length=32)


class CompleteNode(Record):
    kind: Literal["complete_node"]
    node_id: Identifier
    reason: Description
    acceptance_record_ids: list[Identifier] = Field(default_factory=list, max_length=16)
    evidence_by_criterion: dict[str, list[Identifier]] = Field(
        default_factory=dict,
        description="Primary agent: map every criterion ID to observed tool-call IDs.",
    )

    @model_validator(mode="after")
    def one_evidence_source(self):
        if bool(self.acceptance_record_ids) == bool(self.evidence_by_criterion):
            raise ValueError("completion requires either observed calls or legacy acceptance records")
        return self


class CompleteFromChildren(Record):
    kind: Literal["complete_from_children"]
    node_id: Identifier
    reason: Description


ToolAction = Annotated[
    CreateRoot | ReconcileRoot | ReviseWork | CreateChild | Focus | RepairChildConstraints | RefreshDeliverySha
    | Transition | RetireChild | Checklist
    | CompleteNode | CompleteFromChildren | SetUserConstraints,
    Field(discriminator="kind"),
]


class TreeUpdate(Record):
    expected_revision: Annotated[int, Field(strict=True, ge=0)]
    actions: list[ToolAction] = Field(min_length=1, max_length=MAX_TREE_ACTIONS)

    @property
    def source_scope_only(self) -> bool:
        return len(self.actions) == 1 and isinstance(self.actions[0], SetUserConstraints)

    @property
    def control_only_successor(self) -> bool:
        plan = [action for action in self.actions if not isinstance(action, SetUserConstraints)]
        return (len(plan) == 2 and isinstance(plan[0], CreateRoot)
                and isinstance(plan[1], Focus) and plan[1].active_node_id is None)

    def validate_repairs(self, tree):
        repairs = [item for item in self.actions if isinstance(item, RepairChildConstraints)]
        if not repairs:
            return
        if tree is None:
            raise ValueError("constraint repair requires the committed tree")
        plan = [item for item in self.actions if not isinstance(item, SetUserConstraints)]
        focuses = [(index, item) for index, item in enumerate(plan) if isinstance(item, Focus)]
        if (len(focuses) != 1 or focuses[0][1].active_node_id is None
                or focuses[0][0] != len(plan) - 1
                or any(isinstance(item, Transition) and item.status == "active" for item in plan)):
            raise ValueError("repair constraints before focusing the selected child")
        path, current = set(), focuses[0][1].active_node_id
        parents = {key: node.parent_id for key, node in tree.nodes.items()}
        parents.update({item.id: item.parent_id for item in plan if isinstance(item, CreateChild)})
        while current in parents and current not in path:
            path.add(current)
            current = parents[current]
        if any(item.node_id not in path for item in repairs):
            raise ValueError("constraint repair must target the selected child's path")

    def operation(
        self, session_id: str, source: Source, *, completion=None, tree=None,
        repair_recovery=False, successor_verified=False, successor_constraints=(),
        retained_node_ids=frozenset(), control_only_reconciliation=False, repairs_verified=False,
    ) -> Operation:
        import json
        from hashlib import sha256

        if not repairs_verified:
            self.validate_repairs(tree)
        actions = []
        for action in self.actions:
            if isinstance(action, SetUserConstraints):
                raise ValueError("source restrictions require primary scope admission")
            values = action.model_dump()
            if isinstance(action, (CreateRoot, CreateChild)):
                values.pop("kind")
                if isinstance(action, CreateRoot):
                    if not successor_verified:
                        raise ValueError("successor creation requires semantic verification")
                    values["constraints"] = list(dict.fromkeys([
                        *successor_constraints, *action.constraints,
                    ]))
                actions.append(CreateNode(node=Node(**values, source=source)))
            elif isinstance(action, RefreshDeliverySha):
                node = tree.nodes[action.node_id]
                criteria = [criterion.model_copy(update={
                    "description": criterion.description.replace(action.old_sha, action.new_sha),
                }) if criterion.id == action.criterion_id else criterion
                    for criterion in node.criteria]
                actions.append(ReviseNode(revision=Revision(
                    node_id=node.id, outcome=node.outcome, criteria=criteria,
                    constraints=node.constraints,
                )))
            elif isinstance(action, ReconcileRoot):
                node = tree.nodes[action.root_id]
                criteria = (
                    [criterion.model_dump() for criterion in action.criteria]
                    if action.criteria is not None else [
                        criterion.model_copy(update={"description": action.outcome})
                        if criterion.id == "request" and criterion.description == node.outcome
                        else criterion for criterion in node.criteria
                    ]
                )
                actions.append(ReviseNode(revision=Revision(
                    node_id=node.id, outcome=action.outcome, criteria=criteria,
                    constraints=node.constraints,
                )))
                from tars.agentic.objective.objective_semantics import unfinished_descendants

                for _, child in sorted(unfinished_descendants(tree), key=lambda pair: pair[0],
                                       reverse=True):
                    ancestor = child.parent_id
                    while ancestor is not None and ancestor != node.id:
                        if ancestor not in retained_node_ids:
                            break
                        ancestor = tree.nodes[ancestor].parent_id
                    if child.id not in retained_node_ids or ancestor != node.id:
                        actions.append(TransitionNode(
                            node_id=child.id, status="superseded",
                            reason="User corrected the overall objective",
                        ))
            elif isinstance(action, ReviseWork):
                node = tree.nodes[action.node_id]
                actions.append(ReviseNode(revision=Revision(
                    node_id=node.id, outcome=action.outcome,
                    criteria=[criterion.model_dump() for criterion in action.criteria],
                    constraints=node.constraints,
                )))
            elif isinstance(action, RepairChildConstraints):
                node = tree.nodes.get(action.node_id)
                if (node is None or node.parent_id is None or node.status != "pending"
                        and not (repair_recovery and node.status == "active")):
                    raise ValueError("constraint repair requires an existing pending child")
                actions.append(ReviseNode(revision=Revision(
                    node_id=node.id, outcome=node.outcome, criteria=node.criteria,
                    constraints=action.constraints,
                )))
            elif isinstance(action, Focus):
                actions.append(ChangeFocus(**values))
            elif isinstance(action, Transition):
                actions.append(TransitionNode(**values))
            elif isinstance(action, RetireChild):
                actions.append(TransitionNode(
                    node_id=action.node_id, status="superseded",
                    reason=action.reason or "User direction withdrew or superseded this step",
                ))
            elif isinstance(action, (CompleteNode, CompleteFromChildren)):
                if isinstance(completion, dict):
                    actions.extend(completion[action.node_id])
                elif completion is not None and len(self.actions) == 1:
                    actions.extend(completion)
                else:
                    raise ValueError(
                        "completion requires trusted acceptance records and a sole action",
                    )
            else:
                actions.append(SelectChecklist(**values))
        key = sha256(json.dumps([session_id, source.turn_id, source.call_id]).encode()).hexdigest()
        intake_transition = None
        if any(isinstance(action, CreateRoot) for action in self.actions):
            intake_transition = {
                "tool_root_admission": True, "tool_root_verified": True,
                "successor_retained_constraints": list(successor_constraints),
                "control_only_successor": self.control_only_successor,
            }
        elif isinstance(self.actions[0], ReconcileRoot):
            intake_transition = {
                "root_reconciliation": self.model_dump(),
                "compatible_node_ids": sorted(retained_node_ids),
                "control_only_reconciliation": control_only_reconciliation,
            }
        elif isinstance(self.actions[0], RefreshDeliverySha):
            intake_transition = {"delivery_refresh": self.actions[0].model_dump()}
        elif isinstance(self.actions[0], RetireChild):
            intake_transition = {"retire_node": self.model_dump()}
        return Operation(
            session_id=session_id, id=f"tool-tree:{key}", source=source,
            expected_revision=self.expected_revision, action=ChangeSet(actions=actions),
            intake_transition=intake_transition,
        )


def _schema(model=TreeUpdate):
    raw = model.model_json_schema()
    definitions = raw.pop("$defs", {})

    def inline(value):
        if isinstance(value, list):
            return [inline(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            return inline(definitions[value["$ref"].rsplit("/", 1)[-1]])
        return {
            ("anyOf" if key == "oneOf" else key): inline(item)
            for key, item in value.items() if key not in {"title", "discriminator", "default"}
        }

    return inline(raw)


UPDATE_OBJECTIVE_TREE_DEFINITION = {
    "type": "function",
    "function": {
        "name": "UpdateObjectiveTree",
        "description": (
            f"Commit 1-{MAX_TREE_ACTIONS} ordered Objective Tree changes at the projected revision. "
            "In a mixed tool batch, these updates commit first; other tools are admitted "
            "under the resulting state only if every update succeeds and authority remains valid. "
            "For a user-authorized successor, create_root first and change_focus last. "
            "For policy/planning only, use those two actions with active_node_id=null: "
            "no child or tools this turn, and root restrictions govern later work. "
            "For execution, create and focus a concrete child. A new root changes "
            "this session only, not another session's saved objective. "
            "Completed roots cannot gain children. "
            "A scoped authorization for unfinished work corrects the existing root's "
            "constraints during intake; it is not a successor objective to create_root. "
            "Keep the root outcome when the user selects or rejects one approach; "
            "change the child step, not the goal. Use reconcile_root only to correct "
            "the goal against user intent. On a selected continuation, source_quote "
            "must cite a direct user instruction authorizing the root change, not the "
            "selected proposal. Change only criteria that need it. The server retains root "
            "constraints. Optionally follow "
            "with change_focus(active_node_id=null) to leave an obsolete step; then select "
            "new concrete work. Do not expose this bookkeeping in the user answer. "
            "Retain applicable prior safeguards, but not restrictions limited to a "
            "completed stage. The server verifies the successor against user intent. "
            "This tree is internal planning state; repair its errors without asking "
            "the user to reconfirm an unchanged request. "
            "Use retire_node for unfinished steps explicitly withdrawn or replaced by "
            "user direction, with a verbatim quote from the current user turn. Batch "
            "up to 16 retirements, children before parents, without mixing other actions. "
            "Keep uncertain or independent work and distinct restrictions; never retire "
            "the active focus. The server verifies the recorded user history. "
            "Do not create a required child to diagnose acceptance or objective-state "
            "errors; address tool errors directly without turning them into task work. "
            "For an obsolete dynamic branch/upstream delivery SHA criterion, use "
            "refresh_delivery_sha only after a current-turn Shell check confirms the "
            "local HEAD, upstream tracking ref, and live origin branch all match the new SHA. "
            "Run Shell exactly: git branch --show-current && git rev-parse HEAD && "
            "git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' && "
            "git rev-parse '@{upstream}' && git ls-remote --exit-code origin "
            "\"refs/heads/$(git branch --show-current)\". Use that call's ID as evidence_call_id. "
            "Do not revise a SHA the user explicitly pinned. "
            "Create pending children, focus current-root work, select a checklist, or mark "
            "pending/active/blocked, or complete_node alone with server acceptance record IDs. "
            "When completed required children collectively establish a parent's criteria, "
            "use complete_from_children alone; it verifies their committed completion "
            "evidence without refocusing the parent or rereading artifacts. "
            "Focusing a node activates it; do not also transition it to active. "
            "A matching SHA256 Read result returns its acceptance record ID. For a natural-"
            "language criterion, call VerifyObjectiveEvidence on a checkpointed Read of a "
            "directly observable artifact property or an executed Shell measurement/check. "
            "Keep criteria atomic and independently provable; separate file properties, "
            "executed validation, and prohibitions rather than combining them in one claim. "
            "For a requested draft or plan, verify the deliverable itself; unresolved "
            "facts or approvals that the draft explicitly marks as conditional are not "
            "prerequisites for completing the drafting step. Do not turn a later pilot "
            "or external approval into an acceptance criterion for the draft. "
            "Tool call IDs are not acceptance records. If evidence cannot establish a "
            "criterion, report the concrete blocker rather than claim completion. "
            "Call verification after the observation has been recorded, separately from "
            "execution tools. Focusing inherits verified local restrictions automatically; "
            "repair an existing pending child's redundant paraphrases with "
            "repair_child_constraints followed by focus in one call. Never drop distinct "
            "user restrictions; do not ask for attestation to focus. "
            "A digest alone does not verify restrictions: "
            "For an active selected step with stale inherited local scope, use "
            "repair_child_constraints followed by change_focus to that same step; "
            "the server verifies applicable restrictions without clearing focus. "
            "Constrained completion still requires the current user to explicitly attest "
            "compliance with every effective restriction. Ask only at completion, then "
            "re-observe evidence in that turn. "
            "Digest IDs are returned with matching Read evidence. "
            "No rewrites or retirement of existing roots. "
            "Call separately from execution tools; conflicts require a fresh projection."
        ),
        "parameters": _schema(),
    },
}
