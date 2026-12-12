"""Layered system prompt with explicit mode and destination state.

Task procedures live in model-selected skills. User text is not a routing
protocol: matching a word must not activate unrelated instructions.

Exports:
  CORE_TEXT             # the slim static base (test against this for size cap)
  ALL_MODULES_TEXT      # union of mode and destination guidance
  build_system_prompt(state, user_text) -> str   # the runtime entry point
"""

from __future__ import annotations

from typing import Any

from tars.agentic.system_prompt.core import TEXT as CORE_TEXT
from tars.agentic.system_prompt.modules import MODULES

ALL_MODULES_TEXT = "\n".join(module.TEXT for module in MODULES)


def build_system_prompt(state: dict[str, Any] | None, user_text: str | None) -> str:
    state_dict: dict[str, Any] = state or {}
    text = user_text or ""
    parts: list[str] = [CORE_TEXT]
    for module in MODULES:
        if not module.applies(state_dict, text):
            continue
        dynamic_text = getattr(module, "text_for", None)
        if callable(dynamic_text):
            piece = dynamic_text(state_dict)
            if piece:
                parts.append(piece)
        else:
            parts.append(module.TEXT)
    return "\n".join(parts)


__all__ = ["CORE_TEXT", "ALL_MODULES_TEXT", "MODULES", "build_system_prompt"]
