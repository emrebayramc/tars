"""Commit PR usage only when the published body confirms the reported footer."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from tars.agentic.pull_requests.pr_snapshot_tool import normalize_pull_request_reference
from tars.agentic.usage.usage_state import USAGE_LOCK


def commit_reported_pr_usage(state: dict[str, Any], reported_usage: dict[str, Any]) -> None:
    with USAGE_LOCK:
        current = state.get("_usage_pr_checkpoint")
        if isinstance(current, dict) and any(
            isinstance(record, dict)
            and record.get("calls", 0) > (
                reported_usage.get(model, {}).get("calls", 0)
                if isinstance(reported_usage.get(model), dict) else 0
            )
            for model, record in current.items()
        ):
            return
        state["_usage_pr_checkpoint"] = deepcopy(reported_usage)
        pending = state.get("_pending_pr_usage_checkpoint")
        if isinstance(pending, dict) and not pending.get("pr_url") and pending.get(
            "usage"
        ) == reported_usage:
            state.pop("_pending_pr_usage_checkpoint", None)


def bind_pending_pr_usage_call(
    state: dict[str, Any] | None, call_id: str | None, command: str
) -> None:
    from tars.agentic.workspace.shell_command_intent import command_kinds

    if state is None or not call_id or "pr_create" not in command_kinds(command):
        return
    with USAGE_LOCK:
        pending = state.get("_pending_pr_usage_checkpoint")
        if isinstance(pending, dict) and not pending.get("pr_url"):
            pending["call_id"] = call_id
            pending.pop("pr_url", None)


def note_pending_pr_created(state: dict[str, Any], call_id: str, output: str) -> None:
    try:
        url = normalize_pull_request_reference(output.strip())
    except ValueError:
        return
    if not url.startswith("https://"):
        return
    with USAGE_LOCK:
        pending = state.get("_pending_pr_usage_checkpoint")
        if isinstance(pending, dict) and pending.get("call_id") == call_id:
            pending["pr_url"] = url


def confirm_pr_usage_snapshot(
    state: dict[str, Any], reference: object, result: str
) -> None:
    try:
        url = normalize_pull_request_reference(reference)
        snapshot = json.loads(result)
    except (TypeError, ValueError):
        return
    if not isinstance(snapshot, dict) or snapshot.get("filesComplete") is not True:
        return
    body = snapshot.get("body")
    if not isinstance(body, str):
        return
    with USAGE_LOCK:
        pending = state.get("_pending_pr_usage_checkpoint")
        if not isinstance(pending, dict) or pending.get("pr_url") != url:
            return
        lines = body.rstrip("\r\n").splitlines()
        if not lines or lines[-1] != pending.get("footer_line"):
            state.pop("_pending_pr_usage_checkpoint", None)
            return
        reported_usage = pending.get("usage")
        if isinstance(reported_usage, dict):
            commit_reported_pr_usage(state, reported_usage)
            state.pop("_pending_pr_usage_checkpoint", None)
