"""Refresh a criterion's stale delivery SHA from a schema-pinned branch check."""
from __future__ import annotations

import json
import re

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

_HEAD_CHECK = (
    "git branch --show-current && git rev-parse HEAD && "
    "git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' && "
    "git rev-parse '@{upstream}' && "
    'git ls-remote --exit-code origin "refs/heads/$(git branch --show-current)"'
)


def is_delivery_head_check(call):
    _, name, args = call
    return name == "Shell" and isinstance(args, dict) and args.get("command") == _HEAD_CHECK


def verify_delivery_sha_refresh(action, tree, state):
    node = tree.nodes.get(action.node_id)
    if node is None or node.status in {"completed", "cancelled", "superseded"}:
        raise ObjectiveRuntimeError("invalid_operation", "delivery step is not revisable")
    criterion = next((item for item in node.criteria if item.id == action.criterion_id), None)
    if (criterion is None or action.old_sha not in criterion.description
            or action.old_sha == action.new_sha):
        raise ObjectiveRuntimeError("invalid_operation", "criterion does not name the old SHA")
    if (any(action.old_sha in item.user_text
            for item in tree.interpretations.values())
            or any(action.old_sha in str(item.get("content") or "")
                   for item in state.get("history") or []
                   if isinstance(item, dict) and item.get("role") == "user")):
        raise ObjectiveRuntimeError("invalid_operation", "user-pinned delivery SHA cannot change")
    evidence = next((item for item in state.get("_turn_function_chain") or []
                     if item.get("call_id") == action.evidence_call_id
                     and item.get("turn_id") == state.get("_current_turn_id")
                     and item.get("name") == "Shell"
                     and item.get("execution_status") != "not_executed"), None)
    if evidence is None:
        raise ObjectiveRuntimeError(
            "invalid_operation", "current-turn branch and upstream check required",
        )
    try:
        arguments = json.loads(evidence.get("arguments_json") or "{}")
    except (TypeError, ValueError) as exc:
        raise ObjectiveRuntimeError("invalid_operation", "invalid branch check") from exc
    output = str(evidence.get("output") or "").strip().splitlines()
    branch = output[0] if output else ""
    if (not isinstance(arguments, dict) or arguments.get("command") != _HEAD_CHECK
            or evidence.get("exit_code", 0) != 0
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", branch)
            or output != [
                branch, action.new_sha, f"origin/{branch}", action.new_sha,
                f"{action.new_sha}\trefs/heads/{branch}",
            ]):
        raise ObjectiveRuntimeError("invalid_operation", "branch and upstream do not match SHA")
