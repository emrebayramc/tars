"""Verify immutable intake mutations without recomputing historical scope."""
from __future__ import annotations

from hashlib import sha256

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    CreateNode,
    ResolveInterpretation,
    ResolveNewObjective,
    TransitionNode,
)


def verify_primary_admission(
    tree, item, operation, *, approval_call_id=None, question_option=None, selected_action=None, state=None,
):
    metadata = operation.intake_transition or {}
    root = tree.nodes.get(tree.focused_root_id)
    previous_step = tree.nodes.get(tree.active_node_id)
    retain_settled = metadata.get("retained_settled_root") is True
    if retain_settled and (
        root is None or root.status not in {"completed", "cancelled", "superseded"}
        or previous_step is not None or item.status == "applied"
        or approval_call_id is not None or question_option is not None
        or metadata.get("selected_scope") is not None
    ):
        raise ObjectiveRuntimeError("pending_checkpoint", "settled objective intake changed")
    new_root = (
        root is None or (root.status in {"completed", "cancelled", "superseded"}
                         and not retain_settled)
        or metadata.get("selected_new_goal") is True
        or (question_option or {}).get("scope") == "new_goal"
    )
    key = sha256(item.id.encode()).hexdigest()
    root_id = f"request-root:{key}" if new_root else root.id
    resolve_only = retain_settled or approval_call_id is not None or (
        (question_option or {}).get("scope") == "continuation"
        and not new_root and previous_step is not None
    )
    if approval_call_id is not None:
        root_id = root.id if root is not None else None
    create_step = not resolve_only and (new_root or previous_step is None)
    step_id = (
        f"request-step:{key}" if create_step
        else previous_step.id if previous_step is not None else None
    )
    if (
        operation.session_id != tree.session_id or operation.source != item.source
        or operation.id != f"primary:{item.id}:{operation.expected_revision}"
        or metadata.get("root_id") != root_id
        or metadata.get("request_step_id") != step_id
    ):
        raise ObjectiveRuntimeError("pending_checkpoint", "primary admission target changed")
    root_constraints = metadata.get("response_constraints")
    from tars.agentic.primary.primary_constraints import selected_successor_constraints

    records = selected_successor_constraints(tree, selected_action, step_id, state) if (
        new_root and create_step and approval_call_id is None and question_option is None
    ) else None
    if records is not None or "selected_next_action_source" in metadata:
        if (records is None or metadata.get("selected_next_action_source") != selected_action[0]
                or records != metadata.get("constraint_records")
                or list(dict.fromkeys(record["quote"] for record in records))
                != metadata.get("response_constraints")):
            raise ObjectiveRuntimeError("pending_checkpoint", "selected offer restrictions changed")
        root_constraints = list(dict.fromkeys(
            record["quote"] for record in records if record["scope"] != "turn"
        ))
        if root_constraints != metadata.get("root_constraints"):
            raise ObjectiveRuntimeError("pending_checkpoint", "selected offer root restrictions changed")
    resolution = ResolveInterpretation(
        interpretation_id=item.id, resolution="continuation",
    )
    if resolve_only:
        expected_resolution = ChangeSet(actions=[resolution]) if retain_settled else resolution
        if operation.action != expected_resolution:
            raise ObjectiveRuntimeError("pending_checkpoint", "recorded continuation changed")
        return
    if not isinstance(operation.action, ChangeSet):
        raise ObjectiveRuntimeError("pending_checkpoint", "primary admission is not a changeset")
    actions = operation.action.actions
    expected = []

    def created_node(action, node_id, parent_id):
        node = (
            action.root if isinstance(action, ResolveNewObjective)
            else action.node if isinstance(action, CreateNode) else None
        )
        if (
            node is None or node.id != node_id or node.parent_id != parent_id
            or node.source != item.source or node.status != "pending"
            or node.evidence_ids or node.completion_evidence
            or node.required != (parent_id is None)
            or node.constraints != (
                root_constraints if parent_id is None else metadata.get("response_constraints")
            )
        ):
            raise ObjectiveRuntimeError("pending_checkpoint", "recorded request work changed")
        return node

    def next_action():
        if len(expected) >= len(actions):
            raise ObjectiveRuntimeError("pending_checkpoint", "primary admission is incomplete")
        return actions[len(expected)]

    if new_root:
        node = created_node(next_action(), root_id, None)
        expected.append(
            ResolveNewObjective(interpretation_id=item.id, root=node)
            if item.status != "applied" else CreateNode(node=node)
        )
    else:
        if item.status != "applied":
            expected.append(resolution)
        if create_step and root.status == "blocked":
            action = next_action()
            if not isinstance(action, TransitionNode):
                raise ObjectiveRuntimeError("pending_checkpoint", "recorded unblock is unavailable")
            expected.append(TransitionNode(
                node_id=root.id, status="pending", reason=action.reason,
            ))
    if create_step:
        expected.append(CreateNode(node=created_node(next_action(), step_id, root_id)))
    expected.append(ChangeFocus(root_id=root_id, active_node_id=step_id))
    if actions != expected:
        raise ObjectiveRuntimeError("pending_checkpoint", "recorded admission mutations changed")
