from __future__ import annotations

from typing import Any

AUTO_CHAT_MODE = "auto"
DEFAULT_CHAT_MODE = AUTO_CHAT_MODE

VALID_CHAT_MODES = frozenset({"auto", "execute", "plan", "investigate", "video"})

MODE_LABELS = {
    "auto": "Auto",
    "execute": "Execute",
    "plan": "Plan",
    "investigate": "Investigate",
    "video": "Video",
}


def normalize_chat_mode(value: str | None, *, default: str = DEFAULT_CHAT_MODE) -> str:
    mode = (value or "").strip().lower()
    return mode if mode in VALID_CHAT_MODES else default


def mode_label(value: str | None) -> str:
    return MODE_LABELS.get(normalize_chat_mode(value), MODE_LABELS[DEFAULT_CHAT_MODE])


def resolve_chat_mode(
    user_text: str | None,
    state: dict[str, Any] | None,
    *,
    requested_mode: str | None,
) -> str:
    """Resolve IDE chat mode for this turn.

    Explicit picker values win. ``auto`` starts as execute so HTTP/SSE callers
    can accept the request immediately. The agentic turn applies the classifier
    result once routing runs in the background worker.
    """
    del user_text
    picker = normalize_chat_mode(requested_mode, default=AUTO_CHAT_MODE)
    if picker != AUTO_CHAT_MODE:
        if state is not None:
            state.pop("_auto_mode_resolution_pending", None)
        return picker

    if state is not None:
        state["_auto_mode_resolution_pending"] = True
    return "execute"
