"""Active-mode directive injected from `state["_mode"]`.

This module mirrors the IDE-selected mode (execute / plan / investigate / video)
into the system prompt so the model behaves consistently. Keep mode text short
and prescriptive only where it prevents expensive mistakes.

`execute` is the default and adds nothing. `plan` and `investigate` are
read-only guidance layers. `video` is a production mode (optional) with
high-level media workflow reminders only; avoid embedding long formatting or
platform-specific rules here.
"""

from __future__ import annotations

from typing import Any

_PLAN_TEXT = (
    "<active_mode label='plan'>\n"
    "PLAN mode: produce a clear, actionable implementation plan.\n"
    "No edits or mutating Shell commands in this mode — use read-only tools only.\n"
    "End with a concise numbered checklist of next steps and surface any\n"
    "decisions that require user approval for execution. Name the next implementation\n"
    "task directly; do not tell the user to switch modes manually or type a\n"
    "bare 'confirm'.\n"
    "</active_mode>\n"
)

_INVESTIGATE_TEXT = (
    "<active_mode label='investigate'>\n"
    "INVESTIGATE mode: gather facts and reproducible evidence. Provide a short\n"
    "diagnosis (what happened, where the traces are, and the next-smallest-step).\n"
    "Prefer an existing script/CLI/skill before freehand collection.\n"
    "No edits or mutating Shell commands — read-only tools only. Read-only\n"
    "does NOT mean dead-end. State a concrete implementation option in the\n"
    "diagnosis when useful; do not tell the user to switch modes manually\n"
    "or ask for a bare 'confirm'.\n"
    "</active_mode>\n"
)

_VIDEO_TEXT = (
    "<active_mode label='video'>\n"
    "VIDEO mode: create a usable media artifact. Load `video_production` and\n"
    "follow it; keep platform-specific details in project-local scripts.\n"
    "</active_mode>\n"
)


def applies(state: dict[str, Any], user_text: str) -> bool:
    return state.get("_mode") in {"plan", "investigate", "video"}


def text_for(state: dict[str, Any]) -> str:
    mode = state.get("_mode")
    if mode == "plan":
        return _PLAN_TEXT
    if mode == "investigate":
        return _INVESTIGATE_TEXT
    if mode == "video":
        return _VIDEO_TEXT
    return ""


TEXT = _PLAN_TEXT + _INVESTIGATE_TEXT + _VIDEO_TEXT
