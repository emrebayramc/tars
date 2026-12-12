"""A plan approval belongs to the exact continuation that consumes it."""
from __future__ import annotations

from typing import Any


def approved_plan_text(state: dict[str, Any]) -> str:
    plan = state.get("_approved_plan")
    if not isinstance(plan, dict):
        return ""
    uid, token = plan.get("continuation_uid"), plan.get("continuation_token")
    if (
        not isinstance(uid, str) or not uid or not isinstance(token, str) or not token
        or (uid, token) != (state.get("_current_turn_uid"), state.get("_turn_token"))
    ):
        return ""
    return str(plan.get("text") or "").strip()


def revoke_approved_plan(state: dict[str, Any]) -> None:
    state.pop("_approved_plan", None)
    state.pop("_approved_plan_file_path", None)
