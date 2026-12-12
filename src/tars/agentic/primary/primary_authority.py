"""Execution authority is user/policy scope, not a planning revision."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.primary.primary_constraints import latest_scope_operation, validated_records
from tars.agentic.primary.primary_turn_scope import instruction_history, primary_scope_for_state


def authority_environment(state):
    from tars.execution_policy import policy_for_state

    return {
        "mode": state.get("_mode") or state.get("chat_mode") or "execute",
        "repository": state.get("_turn_repository_id") or state.get("repository_id")
        or state.get("working_dir"),
        "policy_revision": policy_for_state(state).revision,
    }


def authority_stamp(state, tree, root_id):
    if primary_scope_for_state(state) is None:
        return None

    uid = state.get("_current_turn_uid")
    from tars.turn_steering import current_user_records

    users = current_user_records(state, uid)
    root = tree.nodes.get(root_id)
    operation = latest_scope_operation(tree, root_id)
    records = validated_records(
        (operation.intake_transition or {}).get("constraint_records") if operation else None,
    )
    latest = next((receipt.operation for receipt in reversed(tree.history)
                   if receipt.operation.source.turn_id == uid
                   and any((receipt.operation.intake_transition or {}).get(flag) is True
                           for flag in ("primary_turn", "primary_scope_update"))), None)
    shared = validated_records(
        (latest.intake_transition or {}).get("constraint_records") if latest else None,
    )
    if records is None:
        inherited = instruction_history(tree, operation) if operation is not None else []
        restrictions = sorted(entry["id"] for entry in inherited
                              if entry.get("scope") == "historical")
    else:
        restrictions = sorted({
            (record["scope"], record["quote"])
            for record in [
                *(record for record in records if record["scope"] == "objective"),
                *(record for record in shared or [] if record["scope"] in {"session", "turn"}),
            ]
        })
    identity = {
        "session_id": tree.session_id, "user_record": users,
        **authority_environment(state),
    }
    scope = {
        "restrictions": restrictions,
        "closed": root is not None and root.status in {"completed", "cancelled", "superseded"},
    }
    return {
        "identity": sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
        "scope": sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest(),
    }
