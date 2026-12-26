"""Current work projection; historical work remains in the durable tree."""
from __future__ import annotations

import json

from tars.agentic.primary.primary_turn_scope import primary_scope_receipt
from tars.agentic.primary.primary_work_state import settled_work_node


def selected_node_ids(tree, turn_id):
    selection = tree.checklist_selections.get(tree.focused_root_id)
    if selection is None:
        return []
    receipt = next((item for item in reversed(tree.history)
                    if item.revision == selection.revision), None)
    if receipt is None or receipt.operation.source.turn_id != turn_id:
        return []
    from tars.agentic.objective.objective_local_scope_history import _actions
    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.objective.objective_state import SelectChecklist

    if not any(
        isinstance(action, SelectChecklist) and action.root_id == tree.focused_root_id
        and set(selection.node_ids).issubset(action.node_ids)
        for action in _actions(receipt.operation.action)
    ):
        raise ObjectiveRuntimeError("invalid_output", "checklist source receipt mismatched")
    return list(selection.node_ids)


def active_ancestry_ids(tree):
    path = []
    node = tree.nodes.get(tree.active_node_id or tree.focused_root_id)
    while node is not None:
        path.append(node.id)
        node = tree.nodes.get(node.parent_id)
    return list(reversed(path))


def current_node_ids(tree, turn_id):
    from tars.agentic.objective.objective_work_view import node_root_id

    current = set(active_ancestry_ids(tree))
    settled = settled_work_node(tree)
    while settled is not None:
        current.add(settled.id)
        settled = tree.nodes.get(settled.parent_id)
    for node in tree.nodes.values():
        if node.source.turn_id != turn_id:
            continue
        ancestor = node
        while ancestor.parent_id is not None:
            ancestor = tree.nodes[ancestor.parent_id]
        if ancestor.id == tree.focused_root_id:
            current.add(node.id)
    for node_id in selected_node_ids(tree, turn_id):
        node = tree.nodes.get(node_id)
        while node is not None:
            current.add(node.id)
            node = tree.nodes.get(node.parent_id)
    # A node created in an older turn can be completed in this one. Keep that
    # committed result visible after focus moves to the next authorized step.
    for receipt in tree.history:
        if receipt.operation.source.turn_id == turn_id:
            current.update(node_id for node_id in receipt.affected_node_ids
                           if node_root_id(tree, node_id) == tree.focused_root_id)
    if tree.focused_root_id is not None:
        current.add(tree.focused_root_id)
    return current


def current_work_nodes(tree, turn_id, *, current=None):
    current = current_node_ids(tree, turn_id) if current is None else current
    revisions = {}
    for receipt in tree.history:
        if receipt.operation.source.turn_id == turn_id:
            revisions.update((node_id, receipt.revision) for node_id in receipt.affected_node_ids)
    settled = settled_work_node(tree)
    priority = [tree.active_node_id, settled.id if settled else None]
    nodes = [node for node in tree.nodes.values() if node.id in current]
    return sorted(nodes, key=lambda node: (
        priority.index(node.id) if node.id in priority else len(priority),
        -revisions.get(node.id, 0),
    ))


def recent_work_decisions(tree):
    decisions = []
    for receipt in reversed(tree.history):
        metadata = receipt.operation.intake_transition or {}
        if metadata.get("root_id") != tree.focused_root_id:
            continue
        for action in reversed((metadata.get("primary_update") or {}).get("actions") or []):
            if action.get("kind") not in {
                "revise_node", "complete_node", "transition_node", "retire_node",
            }:
                continue
            decisions.append({
                "node_id": action["node_id"], "kind": action["kind"],
                "reason": action.get("reason") or action.get("source_quote"),
                "turn_uid": receipt.operation.source.turn_id,
                "evidence_by_criterion": action.get("evidence_by_criterion") or {},
            })
            if len(decisions) == 6:
                return list(reversed(decisions))
    return list(reversed(decisions))


def _root_revision_source(tree, root):
    # Child experiments can outlive the projection's recent-turn window.
    for receipt in reversed(tree.history):
        if root.id not in receipt.affected_node_ids:
            continue
        update = (receipt.operation.intake_transition or {}).get("root_reconciliation") or {}
        for action in update.get("actions", []):
            if action.get("kind") == "reconcile_root" and action.get("root_id") == root.id:
                quote = action.get("source_quote") or ""
                return {"turn_uid": receipt.operation.source.turn_id, "revision": receipt.revision,
                        "source_quote": quote[:320], "omitted_chars": max(0, len(quote) - 320)}
    return None


def primary_objective_projection(tree, turn_id):
    if primary_scope_receipt(tree, turn_id) is None:
        return None
    from tars.agentic.objective.objective_compatibility import committed_blockers
    from tars.agentic.objective.objective_projection import _dedupe_text, _node, _slice
    from tars.agentic.objective.objective_semantics import unfinished_descendants

    current = current_node_ids(tree, turn_id)
    nodes = current_work_nodes(tree, turn_id, current=current)
    root = tree.nodes.get(tree.focused_root_id)
    active = tree.nodes.get(tree.active_node_id)
    settled = settled_work_node(tree)
    historical = [node for node in tree.nodes.values() if node.id not in current]
    payload = {
        "session_id": tree.session_id, "revision": tree.revision,
        "focused_root": _node(root, detail=True) if root is not None else None,
        "active_node": _node(active, detail=True) if active is not None else None,
        "settled_work": _node(settled, detail=True) if settled is not None else None,
        "current_work": _slice([_node(node) for node in nodes if node is not root], 16),
        "required_unfinished_steps": _slice([
            _node(node) for _, node in unfinished_descendants(tree)
            if node.required and node.id not in current
        ], 16, recent=True),
        "other_unfinished": _slice([
            _node(node) for _, node in unfinished_descendants(tree)
            if not node.required and node.id not in current
        ]),
        "blockers": _slice([
            {**_node(tree.nodes[node_id]), **detail}
            for node_id, detail in committed_blockers(tree).items()
            if node_id in current
        ], 16),
        "recent_work_decisions": recent_work_decisions(tree),
        "historical_work_count": len(historical),
        "historical_blocked_count": sum(node.status == "blocked" for node in historical),
    }
    if root is not None and (source := _root_revision_source(tree, root)) is not None:
        payload["focused_root"]["revision_source"] = source
    return (
        f'\n<objective_tree revision="{tree.revision}">\n'
        "Current delivery contract, subordinate to the latest user request. Keep the "
        "outcome and acceptance criteria meaningful: reconcile a stale root; revise "
        "a placeholder child instead of adding message-shaped tasks. Record the user's "
        "chosen behavior and requested coverage as root criteria. Send a plan update together "
        "with the reads or file writes it leads to: it commits first and they run under it. Before delivering a "
        "change compare its actual behavior to those criteria, and account for the "
        "entire requested set, including unmeasured cases. Separate missing requirements "
        "from limits on confidence. When existing receipts establish the root criteria, "
        "complete the root and hand off. Completed children alone are not root evidence. "
        "Check the serving path before activation. Choose the next "
        "action from a remaining gap. Investigation should change a delivery decision; "
        "retain rejected approaches and their reasons until new evidence warrants "
        "revisiting them. Record completion and any replacement work through "
        "UpdateObjectiveTree or terminal work_selection using observed evidence, "
        "or the terminal answer itself for criteria typed evidence_kind=answer, not activity "
        "counts or skill loads. In completion evidence, copy the exact short evidence_ref "
        "from the tool result in place of its call ID. When the whole request is done and a "
        "check run after your last edit passed, finish with status completed and leave "
        "work_selection and delivery_assessment null; TARS records it. A settled milestone is not executable. "
        "Do not invent a successor to finish it or rerun it on continuation. "
        "Select concrete remaining work before further execution when it is authorized. "
        "Finish authorized required work; optional unfinished work is not a delivery prerequisite. "
        "ListObjectiveWork retrieves omitted "
        "work. Do not ask the user to repair bookkeeping.\n"
        + json.dumps(_dedupe_text(payload), ensure_ascii=False).replace("<", "\\u003c")
        + "\n</objective_tree>"
    )
