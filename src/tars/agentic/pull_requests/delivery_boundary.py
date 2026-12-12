from __future__ import annotations

import json
import re
from typing import Any

from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts
from tars.agentic.evidence.invocation_outcome import reported_failure
from tars.agentic.objective.objective_compatibility import objective_fence, task_view
from tars.agentic.pull_requests.pr_usage_checkpoint import note_pending_pr_created
from tars.agentic.tools.tool_mutation import tool_can_mutate
from tars.agentic.workspace.shell_command_intent import command_kinds
from tars.runtime_context import turn_scratch


def _task_ids_by_status(state: dict[str, Any], status: str) -> list[str]:
    tasks = task_view(state)
    if not isinstance(tasks, dict):
        return []
    out: list[str] = []
    for task_id, task in tasks.items():
        if not isinstance(task, dict):
            continue
        if str(task.get("status") or "").strip().lower() == status:
            out.append(str(task.get("id") or task_id))
    return out


def _shell_command(entry: dict[str, Any]) -> str:
    if entry.get("name") != "Shell":
        return ""
    try:
        args = json.loads(str(entry.get("arguments_json") or "{}"))
    except ValueError:
        return ""
    if not isinstance(args, dict):
        return ""
    return str(args.get("command") or "")


def record_delivery_boundary(
    state: dict[str, Any],
    *,
    entries: list[dict[str, Any]],
) -> None:
    """Record that this turn crossed a delivery boundary such as git push/PR create."""
    for entry in entries:
        phases = [
            kind for kind in command_kinds(_shell_command(entry)) if kind in {"push", "pr_create"}
        ]
        raw_output = str(entry.get("output") or "")
        output = raw_output.strip()
        if not output:
            continue
        if not phases or output.startswith(("BLOCKED:", "ERROR:", "TIMEOUT:", "Exit code:")):
            continue
        if entry.get("exit_code", 0) != 0 or re.search(r"\(exit code: -?[1-9]\d*\)", output):
            continue
        receipt, stdout, stderr = _shell_receipt_parts(raw_output)
        if receipt.get("state") != "exited" or receipt.get("code") != 0:
            continue
        if stdout.strip().startswith("{"):
            try:
                structured = json.loads(stdout)
            except ValueError:
                continue  # A malformed receipt cannot prove delivery.
            if isinstance(structured, dict) and structured.get("status") == "timeout":
                continue
        if reported_failure(stdout) or reported_failure(stderr):
            continue
        if phases[-1] == "pr_create":
            note_pending_pr_created(state, str(entry.get("call_id") or ""), stdout)
        record_verified_delivery_stage(
            state, phase=phases[-1], call_id=str(entry.get("call_id") or ""),
            label=str(entry.get("label") or entry.get("name") or ""),
            iteration=entry.get("iteration"),
        )


def record_verified_delivery_stage(
    state: dict[str, Any], *, phase: str, call_id: str, label: str,
    iteration: int | None = None,
) -> None:
    if phase not in {"push", "pr_create"}:
        raise ValueError("delivery boundary requires a successful delivery stage")
    turn_scratch(state)["_delivery_boundary"] = {
        "turn_id": state.get("_current_turn_id"),
        "phase": phase,
        "iteration": iteration,
        "call_id": call_id,
        "label": label,
        "task_ids": list(task_view(state)),
        "objective_fence": objective_fence(state),
        "active_task_ids": _task_ids_by_status(state, "in_progress"),
    }
    from tars.agentic.turn.turn_outcome import record_execution_event

    record_execution_event(state, "delivery_confirmed", delivery_stage=phase, call_id=call_id)


def _shell_may_mutate_after_delivery(args: dict[str, Any] | None) -> bool:
    kinds = command_kinds(str((args or {}).get("command") or ""))
    return any(kind not in {"inspect", "validate"} for kind in kinds)


def delivery_boundary_mutation_block(
    state: dict[str, Any],
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> str | None:
    """A verified delivery is a milestone, not revocation of the user's task."""
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    if primary_scope_for_state(state):
        return None
    shell_may_mutate = tool_name == "Shell" and _shell_may_mutate_after_delivery(args)
    if tool_name == "Shell" and not shell_may_mutate:
        return None
    if not shell_may_mutate and not tool_can_mutate(tool_name, args):
        return None
    boundary = turn_scratch(state).get("_delivery_boundary")
    if not isinstance(boundary, dict):
        return None
    if boundary.get("turn_id") != state.get("_current_turn_id"):
        return None
    if tool_name == "Shell" and boundary.get("phase") == "push":
        kinds = command_kinds(str((args or {}).get("command") or ""))
        if kinds.count("pr_create") == 1 and set(kinds) <= {"inspect", "pr_create"}:
            return None  # PR creation completes delivery; it is not a new code edit.
    return (
        "BLOCKED: a commit/push/PR delivery boundary was already reached in this turn. "
        "Run read-only validation and report the delivered state and remaining work. "
        "A new edit or delivery requires a later user turn, not a new task in this turn."
    )
