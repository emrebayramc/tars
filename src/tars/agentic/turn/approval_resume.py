"""Deterministic handoff for an explicitly approved pending tool batch."""

from __future__ import annotations

import copy
from typing import Any

from tars.execution_approval import approve_pending, clear_approval


def mark_approved_pending_batch(
    state: dict[str, Any], *, user_text: str, approval_kind: str | None
) -> bool:
    """Mark an approved pending batch for direct execution with original call IDs."""
    pending = state.get("pending_tool")
    if not isinstance(pending, dict):
        return False
    if approval_kind != "tool":
        return False

    batch = state.get("_pending_batch")
    pending_id = pending.get("id")
    if not isinstance(batch, list) or not pending_id or not any(
        isinstance(item, (list, tuple)) and len(item) == 3
        and tuple(item) == (pending_id, pending.get("name"), pending.get("args"))
        for item in batch
    ):
        return False
    if not approve_pending(state, user_text=user_text):
        clear_approval(state)
        return False
    state["_approved_pending_batch"] = copy.deepcopy(batch)
    return True


def take_approved_pending_batch(state: dict[str, Any]) -> list[Any] | None:
    """Consume the approval snapshot without replacing its provider call IDs."""
    batch = state.pop("_approved_pending_batch", None)
    if not isinstance(batch, list):
        return None
    state.pop("_pending_batch", None)
    return batch
