"""Validate the model-facing operation before entering the task registry."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Wait(_Action):
    kind: Literal["wait"]


class Status(_Action):
    kind: Literal["status"]


class ReleaseWorkspace(_Action):
    kind: Literal["release_workspace"]


class Cancel(_Action):
    kind: Literal["cancel"]


class Inspect(_Action):
    kind: Literal["inspect"]
    exchange: int = Field(ge=1)
    field: Literal["arguments", "output"]
    start: int = Field(ge=0)
    length: int = Field(ge=1, le=12000)


class Continuation(_Action):
    checkpoint_iterations: int = Field(ge=0)
    progress: str
    remaining_work: str


class Resume(_Action):
    kind: Literal["resume"]
    continuation: Continuation


_ACTION = TypeAdapter(Annotated[
    Wait | Status | Inspect | Resume | Cancel | ReleaseWorkspace, Field(discriminator="kind"),
])


def registry_arguments(args):
    """Old persisted calls retain inspection-only precedence; new calls are disjoint."""
    if "action" not in args:
        if "release_workspace" in args or "cancel" in args:
            raise ValueError("Cancellation and workspace release require an explicit action.kind.")
        return args
    if set(args) != {"task_id", "action"}:
        raise ValueError("AwaitShell accepts task_id and one action; do not mix legacy fields.")
    if not isinstance(args["task_id"], str) or not args["task_id"].strip():
        raise ValueError("AwaitShell task_id must be a nonempty string.")
    action = _ACTION.validate_python(args["action"])
    result = {"task_id": args["task_id"]}
    if isinstance(action, Status):
        result["block_until_ms"] = 0
    elif isinstance(action, Inspect):
        result.update(
            evidence_exchange=action.exchange, evidence_field=action.field,
            evidence_start=action.start, evidence_length=action.length,
        )
    elif isinstance(action, Resume):
        result["continuation"] = action.continuation.model_dump()
    elif isinstance(action, ReleaseWorkspace):
        result["release_workspace"] = True
    elif isinstance(action, Cancel):
        result["cancel"] = True
    return result


def task_actions(task):
    from tars.agentic.subagents.checkpoint import IncompleteTask
    from tars.agentic.subagents.exploration_contract import ExplorationResult

    actions = ["status", "wait"]  # Closed tasks return their receipt immediately.
    if (
        task.evidence_transcript is not None or isinstance(task.result, ExplorationResult)
        or isinstance(task.result, IncompleteTask) and task.result.transcript is not None
    ):
        actions.append("inspect")
    if task.status == "paused" and task.resume is not None and not getattr(
        task.result, "continuation_error", ""
    ):
        actions.append("resume")
    if task.status in {"running", "paused"}:
        actions.append("cancel")
    if (task.status in {"completed", "cancelled", "failed", "incomplete"}
            and task.workspace_path):
        actions.append("release_workspace")
    return {"status": task.status, "available_actions": actions}
