"""Bounded new-PR delivery on the checkout owner, with explicit task reconciliation."""

from __future__ import annotations

import json
import re
import subprocess
import time
from copy import deepcopy
from pathlib import PurePosixPath
from typing import Any

from tars.agentic.evidence.invocation_evidence import _safe_receipt_text
from tars.agentic.pull_requests.pr_usage_checkpoint import commit_reported_pr_usage
from tars.agentic.usage._usage import format_pr_footer, usage_checkpoint, usage_since_pr_checkpoint
from tars.agentic.usage.usage_state import snapshot_usage_state
from tars.agentic.workspace.checkout_executor import run_checkout_command
from tars.runtime_context import turn_resources, turn_scratch

_PR_URL = re.compile(r"https://[^\s/]+/[^\s/]+/[^\s/]+/pull/[1-9]\d*")


def failed_delivery_receipt(error: str) -> str:
    return json.dumps({"status": "failed", "error": _safe_receipt_text(error)}, ensure_ascii=False)


def execute_new_pr_delivery(
    args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
    call_id: str | None = None,
) -> str:
    """Stop at the first failed gate; never retry a side effect implicitly."""
    fields = (
        "delivery_task_id",
        "head_ref",
        "base_ref",
        "title",
        "body",
        "commit_message",
        "validation_command",
    )
    values = {key: str(args.get(key) or "").strip() for key in fields}
    from tars.agentic.objective.objective_compatibility import tree_enabled

    if state is not None and tree_enabled(state):
        from tars.agentic.pull_requests.tree_pr_delivery import execute_tree_delivery

        return execute_tree_delivery(args, cwd, state, call_id)
    task_id = values["delivery_task_id"]
    tasks = (state or {}).get("_task_list")
    task = tasks.get(task_id) if isinstance(tasks, dict) else None
    paths = args.get("intended_paths")
    task = deepcopy(task)
    if (
        not all(values.values())
        or not isinstance(task, dict)
        or task.get("status") != "in_progress"
        or not isinstance(paths, list)
        or not paths
        or any(
            not isinstance(path, str)
            or not path
            or path.startswith(("/", ":"))
            or ".." in PurePosixPath(path).parts
            or "\\" in path
            or str(PurePosixPath(path)) != path
            for path in paths
        )
    ):
        return failed_delivery_receipt(
            "NewPrDelivery requires an active delivery_task_id, explicit PR fields, "
            "and repository-relative intended_paths."
        )
    if "\\n" in values["body"] or "\n" not in values["body"]:
        return failed_delivery_receipt("PR body must contain real Markdown newlines.")
    if values["head_ref"] == values["base_ref"]:
        return failed_delivery_receipt("PR head and base must differ.")
    root = str(args.get("repository_path") or cwd)
    assert state is not None
    receipts: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "status": "failed",
        "delivery_task_id": task_id,
        "task_completed": False,
        "local_head": "",
        "pr_url": "",
        "push_succeeded": False,
        "pr_created": False,
        "working_tree_clean": False,
        "receipts": receipts,
    }
    deadline = time.monotonic() + 600

    def checkpoint() -> None:
        if (
            isinstance(turn_scratch(state).get("_delivery_boundary"), dict)
            and turn_scratch(state)["_delivery_boundary"].get("call_id") == (call_id or "")
        ):
            turn_scratch(state)["_delivery_boundary"]["receipt"] = deepcopy(result)
        callback = state.get("_session_checkpoint")
        if callable(callback):
            callback()

    def finish(stage: str, error: str = "") -> str:
        result["failed_stage"] = stage
        if error:
            result["error"] = error
        checkpoint()
        return json.dumps(result, ensure_ascii=False)

    def run(stage: str, argv: list[str]) -> str | None:
        remaining = int(deadline - time.monotonic())
        try:
            if remaining < 1:
                raise TimeoutError("Delivery exceeded its 600-second total deadline.")
            receipt = run_checkout_command(argv, root, state, timeout=remaining)
        except (OSError, subprocess.TimeoutExpired, RuntimeError, TimeoutError) as exc:
            receipt = {"returncode": -1, "stdout": "", "stderr": str(exc)}
        receipts.append(
            {
                "stage": stage,
                **{
                    key: _safe_receipt_text(value) if isinstance(value, str) else value
                    for key, value in receipt.items()
                },
            }
        )
        if receipt["returncode"] != 0:
            result["failed_stage"] = stage
            return None
        return receipt["stdout"].rstrip("\r\n")

    def boundary(phase: str) -> None:
        turn_scratch(state)["_delivery_boundary"] = {
            "turn_id": state.get("_current_turn_id"),
            "phase": phase,
            "call_id": call_id or "",
            "label": "NewPrDelivery",
            "task_ids": list(tasks),
            "active_task_ids": [task_id],
        }
        checkpoint()

    def object_output(stage: str, argv: list[str]) -> dict[str, Any] | None:
        output = run(stage, argv)
        if output is None:
            return None
        try:
            data = json.loads(output)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            result["failed_stage"] = stage
            result["error"] = "Missing or malformed JSON verification receipt."
            return None
        return data

    for ref in (values["head_ref"], values["base_ref"]):
        if run("ref_format", ["git", "check-ref-format", "--branch", ref]) is None:
            return finish("ref_format")
    if run("workspace", ["git", "rev-parse", "--is-inside-work-tree"]) != "true":
        return finish("workspace", "Checkout is not a Git worktree.")
    repo = object_output("repository", ["gh", "repo", "view", "--json", "defaultBranchRef"])
    if repo is None:
        return finish("repository")
    default = repo.get("defaultBranchRef")
    if not isinstance(default, dict) or not default.get("name"):
        return finish("repository", "Default branch was not established.")
    if values["head_ref"] == default["name"]:
        return finish("checkout_branch", "Cannot deliver a new PR from the default branch.")
    if run("checkout_branch", ["git", "branch", "--show-current"]) != values["head_ref"]:
        return finish("checkout_branch", "Checkout does not match the requested head branch.")
    changed: set[str] = set()
    for stage, argv in (
        ("unstaged", ["git", "diff", "--name-only", "-z"]),
        ("staged", ["git", "diff", "--cached", "--name-only", "-z"]),
        ("untracked", ["git", "ls-files", "--others", "--exclude-standard", "-z"]),
    ):
        output = run(stage, argv)
        if output is None:
            return finish(stage)
        changed.update(path for path in output.split("\0") if path)
    if not changed or changed.difference(paths):
        return finish("change_boundary", "No changes, or unrelated checkout changes exist.")
    for stage, argv in (
        ("validation", ["sh", "-lc", values["validation_command"]]),
        ("diff_check", ["git", "diff", "--check"]),
        ("staged_diff_check", ["git", "diff", "--cached", "--check"]),
    ):
        if run(stage, argv) is None:
            return finish(stage)
    # Validation may create files; recheck scope before staging anything.
    output = run(
        "post_validation_status", ["git", "status", "--porcelain", "-z", "--untracked-files=all"]
    )
    if output is None:
        return finish("post_validation_status")
    entries = output.split("\0")
    for entry in entries:
        if not entry:
            continue
        if len(entry) < 4 or any(kind in entry[:2] for kind in "RC") or entry[3:] not in paths:
            return finish(
                "change_boundary",
                "Validation left changes outside intended_paths, "
                "or a rename needs manual delivery.",
            )
    if run("stage", ["git", "add", "--", *[f":(literal){path}" for path in paths]]) is None:
        return finish("stage")
    if run("commit", ["git", "commit", "-m", values["commit_message"]]) is None:
        return finish("commit")
    head = run("local_head", ["git", "rev-parse", "HEAD"])
    if head is None or not re.fullmatch(r"[0-9a-f]{40,64}", head):
        return finish("local_head", "Missing valid local commit SHA.")
    result["local_head"] = head
    if (
        run(
            "push",
            ["git", "push", "--set-upstream", "origin", f"HEAD:refs/heads/{values['head_ref']}"],
        )
        is None
    ):
        return finish("push")
    result["push_succeeded"] = True
    boundary("push")
    usage_state = snapshot_usage_state(state)
    reported_usage = usage_checkpoint(usage_state)
    footer = format_pr_footer(usage_since_pr_checkpoint(usage_state))
    body = values["body"] + "\n\n" + footer
    url = run(
        "pr_create",
        [
            "gh",
            "pr",
            "create",
            "--base",
            values["base_ref"],
            "--head",
            values["head_ref"],
            "--title",
            values["title"],
            "--body",
            body,
        ],
    )
    if url is None:
        return finish("pr_create")
    if not _PR_URL.fullmatch(url):
        return finish(
            "pr_create",
            "Creation did not return a verifiable PR URL; inspect remote state before retrying.",
        )
    result.update(pr_created=True, pr_url=url)
    boundary("pr_create")
    pr = object_output(
        "pr_head",
        ["gh", "pr", "view", url, "--json", "url,state,headRefOid,headRefName,baseRefName,body"],
    )
    if pr is None:
        return finish("pr_head")
    result["pr_head"] = pr.get("headRefOid")
    if (
        pr.get("state") != "OPEN"
        or pr.get("url") != url
        or pr.get("headRefOid") != head
        or pr.get("headRefName") != values["head_ref"]
        or pr.get("baseRefName") != values["base_ref"]
        or not isinstance(pr.get("body"), str)
        or pr["body"].rstrip("\r\n") != body.rstrip("\r\n")
    ):
        return finish("pr_head", "PR identity or published body verification failed.")
    commit_reported_pr_usage(state, reported_usage)
    current_head = run("final_head", ["git", "rev-parse", "HEAD"])
    if current_head != head:
        return finish("final_head", "Checkout HEAD changed during delivery.")
    clean = run("working_tree", ["git", "status", "--short", "--untracked-files=all"])
    if clean is None or clean:
        return finish("working_tree", "Working tree is not verified clean.")
    result["working_tree_clean"] = True
    current_tasks = state.get("_task_list")
    if (
        not isinstance(current_tasks, dict)
        or current_tasks.get(task_id) != task
        or task.get("status") != "in_progress"
    ):
        return finish("task_linkage", "Linked task changed during delivery; it was not completed.")
    state["_task_list"] = {**current_tasks, task_id: {**task, "status": "completed"}}
    state["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    turn_scratch(state)["_delivery_boundary"]["verified"] = True
    result.update(status="succeeded", task_completed=True)
    callback = turn_resources(state).signal_sse
    if callable(callback):
        callback()
    checkpoint()
    return json.dumps(result, ensure_ascii=False)
