"""Bounded, exact reads of committed local-step restrictions."""
from __future__ import annotations

import json

from tars.agentic.objective.objective_local_constraints import (
    pending_local_scope,
    pending_local_scope_partials,
)
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_storage import storage_for_state

_FRAGMENT_SIZE = 800

GET_OBJECTIVE_CONSTRAINT_DEFINITION = {
    "type": "function",
    "function": {
        "name": "GetObjectiveConstraint",
        "description": (
            "Read one exact source instruction or local-step constraint by its projected "
            "zero-based index. Use view=source for the full originating user request "
            "when a quoted restriction lacks context. Use view=catalog to locate "
            "historical instructions before reading them. Page text with next_char_offset."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "revision": {"type": "integer", "minimum": 0},
                "index": {"type": "integer", "minimum": 0},
                "char_offset": {"type": "integer", "minimum": 0},
                "view": {"type": "string", "enum": ["instruction", "source", "catalog"]},
            },
            "required": ["revision", "index"],
            "additionalProperties": False,
        },
    },
}


def get_objective_constraint(state, args):
    storage = storage_for_state(state)
    session_id = state.get("session_id") or state.get("id")
    if storage is None or not isinstance(session_id, str) or not session_id.strip():
        raise ObjectiveRuntimeError(
            "missing_turn_identity", "constraint read needs session storage",
        )
    tree = storage.runtime(session_id).resume()
    if args["revision"] != tree.revision:
        raise ObjectiveRuntimeError("revision_conflict", "refresh the Objective Tree projection")
    scope = pending_local_scope(tree, tree.focused_root_id) if tree.focused_root_id else None
    constraints = scope or []
    from tars.agentic.primary.primary_request_provenance import instruction_source_kind
    from tars.agentic.primary.primary_turn_scope import primary_instruction_text, primary_scope_for_state

    primary = primary_scope_for_state(state)
    instructions = (primary.get("prior_instructions") or []) if primary else []
    total = len(instructions) if primary else len(constraints)
    index = args["index"]
    offset = args.get("char_offset", 0)
    if (not isinstance(index, int) or isinstance(index, bool) or index < 0
            or index >= total):
        raise ObjectiveRuntimeError(
            "invalid_constraint_cursor", "constraint index or offset is invalid",
        )
    view = args.get("view", "instruction")
    if view == "catalog":
        if not primary or offset != 0:
            raise ObjectiveRuntimeError(
                "invalid_constraint_cursor", "catalog needs primary instructions and no char offset"
            )
        end = min(index + 12, total)
        return json.dumps({
            "revision": tree.revision, "total": total, "next_index": end if end < total else None,
            "items": [{
                "index": i, "source_turn_uid": instructions[i].get("source_turn_uid"),
                "verified_source_kind": instruction_source_kind(tree, state, instructions[i].get("source_turn_uid")),
                "excerpt": primary_instruction_text(tree, instructions[i], state)[:160],
            } for i in range(index, end)],
        }, ensure_ascii=False)
    if view == "instruction":
        constraint = primary_instruction_text(tree, instructions[index], state) if primary else constraints[index]
    elif view == "source":
        source_uid = instructions[index].get("source_turn_uid") if primary else None
        if not source_uid:
            raise ObjectiveRuntimeError("missing_turn_record", "original instruction is unavailable")
        constraint = primary_instruction_text(tree, {"source_turn_uid": source_uid}, state)
    else:
        raise ObjectiveRuntimeError("invalid_constraint_cursor", "unknown instruction view")
    if (not isinstance(offset, int) or isinstance(offset, bool)
            or offset < 0 or offset >= len(constraint)):
        raise ObjectiveRuntimeError(
            "invalid_constraint_cursor", "constraint index or offset is invalid",
        )
    next_offset = offset + _FRAGMENT_SIZE
    return json.dumps({
        "revision": tree.revision,
        "index": index,
        "view": view,
        "total": total,
        **({"id": instructions[index]["id"],
            "source_id": instructions[index].get("source_id") or instructions[index]["id"],
            "source_turn_uid": instructions[index].get("source_turn_uid"),
            "verified_source_kind": instruction_source_kind(
                tree, state, instructions[index].get("source_turn_uid"),
            ),
            "scope": instructions[index].get("scope")} if primary else {}),
        "partially_superseded": constraint in pending_local_scope_partials(
            tree, tree.focused_root_id,
        ),
        "fragment": constraint[offset:next_offset],
        "next_char_offset": next_offset if next_offset < len(constraint) else None,
    }, ensure_ascii=False)
