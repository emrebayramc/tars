"""Bounded authoritative replay after provider response continuity fails."""

from __future__ import annotations

import logging
import os
from typing import Any

from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.turn.turn_state import _apply_replay_pressure_budget_if_needed

_log = logging.getLogger("tars.agentic")
_AUTO_DISABLED_REPLAY_TRIGGER_CHARS = int(
    os.environ.get("TARS_AUTO_DISABLED_REPLAY_TRIGGER_CHARS") or "120000"
)
_AUTO_DISABLED_REPLAY_BUDGET_CHARS = int(
    os.environ.get("TARS_AUTO_DISABLED_REPLAY_BUDGET_CHARS") or "30000"
)


def _tool_replay_chars(input_items: list[dict[str, Any]]) -> int:
    total = 0
    for item in input_items:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "function_call":
            total += len(str(item.get("name") or ""))
            total += len(str(item.get("arguments") or ""))
        elif item_type == "function_call_output":
            from tars.agentic.context.context_telemetry import _role_message_metrics

            total += _role_message_metrics(item.get("output"))[0]
    return total


def _bounded_auto_disabled_replay(
    state: dict[str, Any],
    *,
    instructions: str,
    input_items: list[dict[str, Any]],
    user_text: str,
    trigger_chars: int = _AUTO_DISABLED_REPLAY_TRIGGER_CHARS,
    budget_chars: int = _AUTO_DISABLED_REPLAY_BUDGET_CHARS,
    build_input: Any = _build_iteration_input,
    apply_budget: Any = _apply_replay_pressure_budget_if_needed,
) -> list[dict[str, Any]]:
    """Bound whole-turn tool replay when provider continuity is unavailable."""
    replay_chars = _tool_replay_chars(input_items)
    if replay_chars < trigger_chars:
        return apply_budget(
            state,
            instructions=instructions,
            input_items=input_items,
            user_text=user_text,
        )

    budget = max(1, budget_chars)
    current = state.get("_context_pressure_replay_budget")
    if isinstance(current, int) and current > 0:
        budget = min(budget, current)
    state["_context_pressure_replay_budget"] = budget
    state["_response_chaining_auto_disabled_replay_bounded"] = (
        int(state.get("_response_chaining_auto_disabled_replay_bounded") or 0) + 1
    )
    _log.warning(
        "response chaining auto-disabled; bounding local replay chars=%d budget=%d",
        replay_chars,
        budget,
    )
    rebuilt = build_input(state, user_text)
    return apply_budget(
        state,
        instructions=instructions,
        input_items=rebuilt,
        user_text=user_text,
    )
