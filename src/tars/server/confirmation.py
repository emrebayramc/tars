from __future__ import annotations

import json
import re
from dataclasses import dataclass

_APPROVAL_COMMAND_RE = re.compile(
    r"^\s*\[\[TARS_APPROVAL_COMMAND(?::([a-z_]+))?\]\]",
    re.IGNORECASE,
)
STALE_TOOL_APPROVAL = "This tool approval has expired or no longer matches. No command was run."
STALE_PLAN_APPROVAL = "This plan approval has expired or no longer matches. Nothing was executed."
ALWAYS_UNAVAILABLE = "This request has no folder that can always be allowed."
APPROVAL_KINDS = ("plan", "tool")
APPROVAL_DECISIONS = ("approve", "reject", "always")


PLAN_APPROVAL_BLOCKED_PREFIX = "Cannot execute the approved plan:"


@dataclass(frozen=True)
class ApprovalDecision:
    """A client's typed decision on the pending item published by turn `target`."""

    kind: str
    decision: str
    target: str

    @property
    def command_kind(self) -> str:
        return f"{self.kind}_cancel" if self.decision == "reject" else self.kind


def parse_approval_decision(raw: str | dict | None) -> ApprovalDecision | None:
    """Parse the `approval` request field: {"kind", "decision", "target"}."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict) or set(value) != {"kind", "decision", "target"}:
        raise ValueError("approval must be an object with kind, decision and target")
    kind, decision, target = value["kind"], value["decision"], value["target"]
    if kind not in APPROVAL_KINDS or decision not in APPROVAL_DECISIONS:
        raise ValueError("approval kind must be plan|tool and decision approve|reject|always")
    if not isinstance(target, str) or not target.strip():
        raise ValueError("approval target must be the turn id that published the pending item")
    return ApprovalDecision(kind, decision, target.strip())


def approval_command_message(kind: str) -> str:
    if kind == "plan":
        return "[[TARS_APPROVAL_COMMAND:plan]] The pending plan was approved. Execute the approved plan now."
    if kind == "plan_cancel":
        return "[[TARS_APPROVAL_COMMAND:plan_cancel]] The user rejected the pending plan."
    if kind == "tool":
        return (
            "[[TARS_APPROVAL_COMMAND:tool]] The user requested approval of the pending tool. "
            "Check the tool receipt for what ran."
        )
    if kind == "tool_cancel":
        return "[[TARS_APPROVAL_COMMAND:tool_cancel]] Cancel the pending tool request."
    raise ValueError(f"unknown approval command kind: {kind!r}")


def approval_command_kind(message: str) -> str | None:
    match = _APPROVAL_COMMAND_RE.match(message or "")
    if not match:
        return None
    return (match.group(1) or "").lower()


def current_tool_approval(
    state, source_turn_uid: str | None, *, workspace_dir: str | None = None,
):
    # Approval publication ends the turn, so its UID identifies one frozen batch.
    from tars.agentic.turn.turn_tool_approval import approval_batch_matches

    pending = state.get("pending_tool")
    batch = state.get("_pending_batch")
    if (
        bool(source_turn_uid)
        and source_turn_uid == state.get("_current_turn_uid")
        and isinstance(pending, dict)
        and bool(pending.get("id"))
        and source_turn_uid == pending.get("approval_turn_uid")
        and approval_batch_matches(
            pending, batch,
            workspace_dir or state.get("_turn_working_dir") or state.get("working_dir"),
        )
    ):
        return pending, batch
    return None


def current_plan_approval(state, source_turn_uid: str | None):
    pending = state.get("_pending_plan")
    if bool(source_turn_uid) and isinstance(pending, dict) and pending.get("turn_uid") == source_turn_uid:
        return pending
    return None


def _always_allow_folders(state) -> None:
    """Remember the folders that the pending approval showed, then continue as an approval."""
    from tars.project.allowed_folders import allow_folders

    folders = (state["pending_tool"].get("outside_project") or {}).get("folders")
    if not folders:
        raise ValueError(ALWAYS_UNAVAILABLE)
    allow_folders(str(state.get("user_id") or ""), folders)


def resolve_approval(
    state, approval: ApprovalDecision | None, message: str = "", *, workspace_dir: str | None = None,
) -> str | None:
    """Validate a typed approval under the session lock, before admitting a turn.

    Returns the internal approval command kind, or None for an ordinary message.
    """
    if approval_command_kind(message) is not None:
        raise ValueError("Approval commands are internal; send a typed approval instead.")
    if approval is None:
        return None
    if message.strip():
        raise ValueError("Send an approval decision without message text.")
    if approval.kind == "tool":
        if not current_tool_approval(state, approval.target, workspace_dir=workspace_dir):
            raise ValueError(STALE_TOOL_APPROVAL)
        if approval.decision == "always":
            _always_allow_folders(state)
    elif approval.decision == "always":
        raise ValueError(ALWAYS_UNAVAILABLE)
    elif current_plan_approval(state, approval.target) is None:
        raise ValueError(STALE_PLAN_APPROVAL)
    return approval.command_kind
