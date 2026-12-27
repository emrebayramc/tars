"""Read-only compatibility views of settled Objective Tree commits."""
from __future__ import annotations

from copy import deepcopy

from tars.agentic.objective.objective_state import ChangeSet, ResolveInterpretation, TransitionNode
from tars.agentic.objective.objective_storage import storage_for_state
from tars.attachments import attachment_message_text

_CHECKLIST_LIMIT = 32


def tree_enabled(state: dict) -> bool:
    return storage_for_state(state) is not None


def committed_blockers(tree) -> dict:
    remaining = {node.id for node in tree.nodes.values() if node.status == "blocked"}
    if not remaining:
        return {}
    details = {}
    for receipt in reversed(tree.history):
        action = receipt.operation.action
        actions = action.actions if isinstance(action, ChangeSet) else [action]
        for part in reversed(actions):
            changes = part.changes if isinstance(part, ResolveInterpretation) else [part]
            for change in reversed(changes):
                if (isinstance(change, TransitionNode) and change.status == "blocked"
                        and change.node_id in remaining):
                    details[change.node_id] = {
                        "blocked_reason": change.reason,
                        "source_turn_uid": receipt.operation.source.turn_id,
                    }
                    remaining.remove(change.node_id)
        if not remaining:
            break
    return details


def _blocked_details(state: dict, tree, focused) -> dict:
    turns = {
        turn["turn_uid"]: turn["turn_id"] for turn in state.get("turns") or []
        if isinstance(turn, dict) and isinstance(turn.get("turn_uid"), str)
        and type(turn.get("turn_id")) is int
    }
    blockers = committed_blockers(tree)
    return {
        node.id: {
            "blocked_reason": detail["blocked_reason"],
            "blocked_at_turn": turns.get(detail["source_turn_uid"]),
        }
        for node in focused if node.status == "blocked"
        if (detail := blockers.get(node.id)) is not None
    }


def _request_names(state: dict) -> dict[str, str]:
    """What the user typed, for work named after a message with attachments."""
    from tars.agentic.primary.primary_turn_scope import request_outcome

    return {
        request_outcome(entry["content"]): attachment_message_text(entry)
        for entry in state.get("history") or []
        if isinstance(entry, dict) and entry.get("attachment_names")
    }


def publish_compatibility_view(state: dict, tree) -> None:
    names = _request_names(state)
    root = tree.nodes.get(tree.focused_root_id)
    active = tree.nodes.get(tree.active_node_id)
    focused = []
    for node in tree.nodes.values():
        ancestor = node
        while ancestor.parent_id is not None:
            ancestor = tree.nodes[ancestor.parent_id]
        if ancestor.id == tree.focused_root_id:
            focused.append(node)
    blocked_details = _blocked_details(state, tree, focused)
    tasks = {
        node.id: {
            "id": node.id, "description": names.get(node.outcome, node.outcome),
            "status": "in_progress" if node.status == "active" else node.status,
            "required": node.required, "parent_id": node.parent_id,
            "objective_revision": tree.revision,
            "completion_evidence": deepcopy(node.completion_evidence),
            **blocked_details.get(node.id, {}),
        }
        for node in focused
    }
    selection = tree.checklist_selections.get(tree.focused_root_id)
    ids = selection.node_ids if selection else list(tasks)
    from tars.agentic.primary.primary_task_projection import (
        active_ancestry_ids,
        current_node_ids,
        selected_node_ids,
    )
    from tars.agentic.primary.primary_turn_scope import primary_scope_receipt

    primary = primary_scope_receipt(tree, state.get("_current_turn_uid"))
    current = None
    if primary is not None:
        current = current_node_ids(tree, state.get("_current_turn_uid"))
        ids = list(dict.fromkeys([
            tree.active_node_id,
            *active_ancestry_ids(tree),
            *selected_node_ids(tree, state.get("_current_turn_uid")),
            *(node_id for node_id in tasks if node_id in current),
        ]))
    ids = [key for key in ids if key in tasks and (
        key == tree.focused_root_id or tasks[key]["status"] != "superseded"
    )]
    shown = ids[:_CHECKLIST_LIMIT]
    # A new message keeps finished work in the tree until it selects its own.
    finished_earlier = (
        primary is not None
        and (primary.operation.intake_transition or {}).get("retained_settled_root") is True
        and not any(
            node_id in tasks for receipt in tree.history
            if receipt.operation.source.turn_id == state.get("_current_turn_uid")
            for node_id in receipt.affected_node_ids
        )
    )
    ancestry = []
    node = active or root
    while node is not None:
        ancestry.append(node)
        node = tree.nodes.get(node.parent_id)
    constraints = list(dict.fromkeys(
        constraint for node in reversed(ancestry) for constraint in node.constraints
    ))
    if root is not None and root.status in {"completed", "cancelled", "superseded"}:
        from tars.agentic.primary.primary_constraints import inherited_constraints

        records = inherited_constraints(tree, root.id)
        if records is not None:
            constraints = list(dict.fromkeys(record["quote"] for record in records))
    view = {
        "revision": tree.revision,
        "focused_root_id": tree.focused_root_id,
        "active_node_id": tree.active_node_id,
        "main_objective": names.get(root.outcome, root.outcome) if root else "",
        "current_objective": (
            names.get(active.outcome, active.outcome) if active and active is not root else ""
        ),
        "constraints": constraints,
        "tasks": tasks,
        "checklist": {key: tasks[key] for key in shown if key in tasks},
        "checklist_revision": selection.revision if selection else tree.revision,
        "omitted": max(0, len(ids) - len(shown)),
        "finished_earlier": finished_earlier,
        **({
            "current_node_ids": sorted(current),
            "historical_work_count": sum(node_id not in current for node_id in tree.nodes),
        } if current is not None else {}),
    }
    # Publish the snapshot atomically; legacy fields are disposable derived caches.
    state["_objective_compatibility"] = view
    state["main_objective"] = view["main_objective"]
    state["current_objective"] = view["current_objective"]
    state["_canonical_constraints"] = constraints.copy()
    state["_objective_revision"] = tree.revision
    state["_task_list"] = deepcopy(view["checklist"])
    state["_task_list_version"] = tree.revision
    if tasks:
        from tars.agentic.usage.execution_budget import record_execution_plan

        record_execution_plan(state)


def task_view(state: dict, *, checklist: bool = False) -> dict:
    if state.get("_objective_delegation") is not None:
        return deepcopy(state.get("_delegated_task_list") or {})
    view = state.get("_objective_compatibility")
    if isinstance(view, dict):
        return deepcopy(view.get("checklist" if checklist else "tasks") or {})
    if tree_enabled(state):
        return {}
    tasks = state.get("_task_list")
    return deepcopy(tasks) if isinstance(tasks, dict) else {}


def _visible_tree_nodes(view: dict) -> list[dict]:
    tasks = view["tasks"]
    root_id = view["focused_root_id"]
    visible = {
        node_id for node_id, node in tasks.items()
        if node_id == root_id or node["status"] != "superseded"
    }
    nodes = []
    for node_id in tasks:
        if node_id not in visible:
            continue
        node = tasks[node_id]
        parent_id = node["parent_id"]
        while parent_id is not None and parent_id not in visible:
            parent = tasks.get(parent_id)
            parent_id = parent["parent_id"] if parent is not None else None
        nodes.append({**node, "parent_id": parent_id})
    return nodes


def compatibility_snapshot(state: dict, *, current_only=False) -> dict:
    view = state.get("_objective_compatibility")
    if isinstance(view, dict):
        nodes = _visible_tree_nodes(view)
        historical_count = 0
        if current_only and state.get("_primary_turn_scope"):
            shown = set(view.get("current_node_ids", view["checklist"]))
            historical_count = view.get(
                "historical_work_count", sum(node["id"] not in shown for node in nodes),
            )
            nodes = [node for node in nodes if node["id"] in shown]
        checklist = {} if view.get("finished_earlier") else task_view(state, checklist=True)
        if len(checklist) > 1:
            # The goal is shown as the objective; as a task it repeats its first step.
            checklist.pop(view["focused_root_id"], None)
        return {
            "main_objective": view["main_objective"],
            "current_objective": view["current_objective"],
            "objective_revision": view["revision"],
            "checklist_revision": view["checklist_revision"],
            "task_list_omitted": view["omitted"],
            "task_list": list(checklist.values()),
            "objective_tree": {
                "revision": view["revision"],
                "root_id": view["focused_root_id"],
                "active_node_id": view["active_node_id"],
                "nodes": nodes,
                **({"historical_work_count": historical_count} if current_only else {}),
            },
        }
    legacy = not tree_enabled(state)
    checklist = task_view(state, checklist=True)
    if checklist == state.get("_finished_task_list"):
        checklist = {}
    return {
        "main_objective": str(state.get("main_objective") or "") if legacy else "",
        "current_objective": str(state.get("current_objective") or "") if legacy else "",
        "objective_revision": None,
        "task_list": list(checklist.values()),
        "objective_tree": None,
    }


def objective_fence(state: dict) -> tuple:
    view = state.get("_objective_compatibility")
    if isinstance(view, dict):
        return ("tree", view["revision"])
    if tree_enabled(state):
        return ("tree", None)
    return ("legacy", int(state.get("_canonical_state_revision") or 0))
