"""Paginated reads of committed work under the focused objective."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_storage import storage_for_state
from tars.agentic.objective.objective_work_view import (
    ObjectiveContractError,
    node_detail,
    node_root_id,
    node_summary,
)

LIST_OBJECTIVE_WORK_DEFINITION = {
    "type": "function",
    "function": {
        "name": "ListObjectiveWork",
        "description": (
            "Read work omitted from the current projection, or look up an exact node_id. "
            "Omit revision for a fresh first page or node lookup; use the returned revision "
            "for subsequent pages. scope=root pages the focused root; session includes "
            "other roots; delivery returns the full latest assessment and pages "
            "source-linked holds, working context, and counts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "revision": {
                    "type": "integer", "minimum": 0,
                    "description": "Snapshot revision, required only when offset is positive.",
                },
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 16},
                "status": {
                    "type": "string",
                    "enum": ["pending", "active", "blocked", "completed", "cancelled",
                             "superseded"],
                },
                "scope": {"type": "string", "enum": ["current", "root", "session", "delivery"]},
                "node_id": {
                    "type": "string", "minLength": 1,
                    "description": "Exact node in the focused root; scope=session permits another root.",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
}


def list_objective_work(state, args):
    if not isinstance(args, dict) or set(args) - {
        "revision", "offset", "limit", "status", "scope", "node_id",
    }:
        raise ObjectiveRuntimeError("invalid_work_cursor", "invalid work listing arguments")
    storage = storage_for_state(state)
    session_id = state.get("session_id") or state.get("id")
    if storage is None or not isinstance(session_id, str) or not session_id.strip():
        raise ObjectiveRuntimeError("missing_turn_identity", "work listing needs session storage")
    tree = storage.runtime(session_id).resume()
    if "revision" in args and (
        type(args["revision"]) is not int or args["revision"] != tree.revision
    ):
        raise ObjectiveContractError(
            "revision_conflict", "Work lookup revision changed; no work was modified.",
            requested_revision=args.get("revision"), current_revision=tree.revision,
        )
    offset, limit, status = args.get("offset", 0), args.get("limit", 8), args.get("status")
    scope = args.get("scope", "current")
    node_id = args.get("node_id")
    if (
        type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 16
        or not isinstance(scope, str) or scope not in {"current", "root", "session", "delivery"}
        or (node_id is not None and (not isinstance(node_id, str) or not node_id.strip()))
        or (status is not None and (
            not isinstance(status, str)
            or status not in {"pending", "active", "blocked", "completed", "cancelled",
                              "superseded"}
        ))
    ):
        raise ObjectiveRuntimeError("invalid_work_cursor", "invalid work page or status")
    if offset and "revision" not in args:
        raise ObjectiveContractError(
            "invalid_work_cursor", "Subsequent pages require the first page's revision.",
            current_revision=tree.revision,
        )
    if scope == "delivery":
        from tars.agentic.pull_requests.delivery_records import delivery_record_page

        if status is not None or node_id is not None:
            raise ObjectiveRuntimeError("invalid_work_cursor", "delivery records use their own statuses")
        return json.dumps({
            "revision": tree.revision, **delivery_record_page(state, offset, limit),
        }, ensure_ascii=False)
    if node_id is not None:
        if offset or status is not None:
            raise ObjectiveRuntimeError("invalid_work_cursor", "node_id lookup cannot use offset or status")
        node = tree.nodes.get(node_id)
        if node is None or scope != "session" and node_root_id(tree, node_id) != tree.focused_root_id:
            raise ObjectiveContractError(
                "invalid_work_cursor", "Node is unavailable in the requested scope.",
                node_id=node_id, scope=scope, revision=tree.revision,
            )
        return json.dumps({
            "revision": tree.revision, "scope": scope, "total": 1,
            "items": [node_detail(tree, node)], "next_offset": None,
        }, ensure_ascii=False)
    from tars.agentic.primary.primary_task_projection import current_work_nodes

    candidates = (
        current_work_nodes(tree, state.get("_current_turn_uid"))
        if scope == "current" else tree.nodes.values()
    )
    nodes = [
        node_summary(node) for node in candidates
        if (scope == "session" or node.id != tree.focused_root_id
            and node_root_id(tree, node.id) == tree.focused_root_id)
        and (status is None or node.status == status)
    ]
    page = nodes[offset:offset + limit]
    next_offset = offset + len(page)
    return json.dumps({
        "revision": tree.revision, "scope": scope, "total": len(nodes), "items": page,
        "next_offset": next_offset if next_offset < len(nodes) else None,
    }, ensure_ascii=False)
