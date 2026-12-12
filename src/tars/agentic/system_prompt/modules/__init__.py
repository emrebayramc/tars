"""System-prompt modules selected only from explicit runtime state.

Each module exposes:
  TEXT: str               # the rule block to inject
  applies(state, user_text) -> bool   # mode or destination selector

`build_system_prompt` walks `MODULES` in order and concatenates the TEXT of
every module whose `applies(...)` returns True.

Task-specific procedures belong in skills, not keyword-selected injections.
"""

from __future__ import annotations

from tars.agentic.system_prompt.modules import (
    mode_directive,
    response_formatting,
)

MODULES = (
    mode_directive,
    response_formatting,
)
