"""Turn posture and reasoning-effort policy.

This module deliberately owns no model choice.  A session's primary model is
chosen at creation and never inferred from a user prompt.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal

from tars.agentic.objective.conversation_transition import (
    ConversationTransitionOut,
    ObjectiveUpdatePolicy,
)

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]

_DEFAULT_REASONING_EFFORT: ReasoningEffort = "medium"

_EFFORT_ALIASES = {
    "none": "none",
    "minimal": "minimal",
    "min": "minimal",
    "low": "low",
    "medium": "medium",
    "med": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "x_high": "xhigh",
    "extra_high": "xhigh",
    "extrahigh": "xhigh",
    "max": "max",
    "maximum": "max",
}

def normalize_reasoning_effort(value: Any) -> ReasoningEffort:
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    mapped = _EFFORT_ALIASES.get(raw)
    if mapped is None:
        return _DEFAULT_REASONING_EFFORT
    return mapped  # type: ignore[return-value]


def default_reasoning_effort() -> ReasoningEffort:
    return normalize_reasoning_effort(
        os.environ.get("TARS_DEFAULT_REASONING_EFFORT", _DEFAULT_REASONING_EFFORT)
    )


@dataclass(frozen=True)
class TaskPosture:
    """Non-model turn policy consumed by mode, budget, and UI code."""

    task_size: Literal["small", "standard", "complex"]
    reasoning_effort: str
    chat_mode: str
    objective_update: ObjectiveUpdatePolicy
    conversation_transition: ConversationTransitionOut
