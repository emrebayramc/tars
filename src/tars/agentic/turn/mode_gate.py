from __future__ import annotations

from typing import Any

from tars.agentic.usage.execution_budget import (
    sync_execution_budget,
)


def _sync_complex_plan_gate(state: dict[str, Any], user_text: str) -> None:
    """Sync the budget from the primary posture; no prompt-based routing."""
    from tars.agentic.primary.primary_turn_scope import primary_posture

    del user_text
    sync_execution_budget(state, primary_posture(state))
