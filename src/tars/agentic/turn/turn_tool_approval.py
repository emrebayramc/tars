"""Publish an exact approval request for calls that have not executed."""
from __future__ import annotations

import json
from hashlib import sha256
from textwrap import indent

from tars.credential_redaction import redact_credentials
from tars.execution_approval import clear_approval, mark_pending_approval_published
from tars.execution_policy import (
    admission,
    approval_index,
    freeze_pending_approval,
    policy_for_state,
)
from tars.server.repository_context import resolved_workspace_path

TOOL_APPROVAL_NOTICE = "Tool approval required to continue."


def _batch_digest(batch):
    return sha256(json.dumps(batch, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _contains_credential(value):
    if isinstance(value, str):
        return redact_credentials(value) != value
    if isinstance(value, dict):
        fields = {key: item for key, item in value.items() if isinstance(item, str) and item}
        serialized = json.dumps(fields)
        return (
            redact_credentials(serialized) != serialized
            or any(_contains_credential(item) for item in value.values())
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_credential(item) for item in value)
    return False


def _batch_contains_credential(batch):
    from tars.agentic.evidence.invocation_evidence import curl_credential_source

    return _contains_credential(batch) or any(
        name == "Shell" and isinstance(command := args.get("command"), str)
        and curl_credential_source(command) is not None
        for _, name, args in batch
    )


def approval_batch_matches(pending, batch, cwd):
    return (
        isinstance(pending, dict) and isinstance(batch, list) and bool(batch)
        and bool(pending.get("approval_cwd"))
        and pending["approval_cwd"] == resolved_workspace_path(cwd)
        and pending.get("approval_batch_sha256") == _batch_digest(batch)
        and not _batch_contains_credential(batch)
    )


def tool_approval_preview(batch, pending):
    operations = {
        "working_directory": pending["approval_cwd"],
        **({"outside_project": pending["outside_project"]} if pending.get("outside_project") else {}),
        "operations": [{"tool": name, "arguments": args} for _, name, args in batch],
    }
    return (
        TOOL_APPROVAL_NOTICE + " Approval authorizes all operations shown below.\n\n"
        + indent(json.dumps(operations, sort_keys=True, indent=2), "    ")
    )


def select_tool_approval(state, batch, cwd):
    """Select an approval only from calls the current objective can admit."""
    from tars.agentic.evidence.action_log import _find_unsafe_bash
    from tars.agentic.objective.objective_step_admission import objective_step_admission
    from tars.agentic.workspace.outside_project import outside_changes

    def needs_approval(calls):
        return next((
            index for index, call in enumerate(calls)
            if _find_unsafe_bash([call]) is not None or outside_changes(state, [call], cwd)
        ), None)

    policy = policy_for_state(state)
    if not policy.configured:
        if needs_approval(batch) is None or any(name == "AskQuestion" for _, name, _ in batch):
            return batch, None, None
    elif policy.ask == "off" or not any(
        admission(state, call_id, name, args, cwd)[0] == "ask" for call_id, name, args in batch
    ):
        return batch, None, None

    step_block = objective_step_admission(state, batch)
    eligible = step_block.retained_calls(batch) if step_block is not None else batch
    return eligible, approval_index(state, eligible, cwd, needs_approval), step_block


def publish_tool_approval(
    state, batch, index, cwd, finish, *, step_block, source_batch, iteration, user_text,
):
    if step_block is not None:
        from tars.agentic.objective.objective_result_fence import record_tool_evidence_and_checkpoint

        rejected = [call for call in source_batch if call[0] not in step_block.observation_ids]
        record_tool_evidence_and_checkpoint(
            state, iteration=iteration, batch=rejected, user_text=user_text,
            tool_results=[step_block.rejection(state, call_id) for call_id, _, _ in rejected],
        )
    if _batch_contains_credential(batch):
        return finish(
            "Tool approval was blocked because the arguments contain credential-like data. "
            "No operation ran.",
            event_type="blocked",
        )
    from tars.agentic.workspace.outside_project import folders_to_allow, outside_changes

    outside = outside_changes(state, batch, cwd)
    batch = freeze_pending_approval(state, batch, cwd)
    call_id, name, args = batch[index]
    approval_cwd = resolved_workspace_path(cwd)
    updates = {
        "pending_tool": {
            "id": call_id, "name": name, "args": args,
            "approval_turn_uid": state.get("_current_turn_uid"),
            "approval_cwd": approval_cwd, "approval_batch_sha256": _batch_digest(batch),
            **({"outside_project": {"paths": outside, "folders": folders_to_allow(state, outside, cwd)}}
               if outside else {}),
        },
        "_pending_batch": batch,
    }
    published = finish(TOOL_APPROVAL_NOTICE, event_type="approval", updates=updates)
    if published:
        mark_pending_approval_published(state)
    else:
        clear_approval(state)
    return published
