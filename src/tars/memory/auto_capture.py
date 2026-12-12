import logging
from typing import Any

from tars.memory.retrieval import _vector_enabled

_log = logging.getLogger("tars.memory.auto_capture")

_MIN_TEXT_LENGTH = 30


def auto_capture_hook(state: dict[str, Any]) -> None:
    if not _vector_enabled():
        return

    working_dir = state.get("working_dir") or ""
    if not working_dir:
        return

    user_text = (state.get("user_text") or "").strip()
    assistant_text = (state.get("assistant_text") or "").strip()
    intent = state.get("last_intent") or state.get("current_intent") or "unknown"

    if len(user_text) < _MIN_TEXT_LENGTH and len(assistant_text) < _MIN_TEXT_LENGTH:
        return

    combined = f"Q: {user_text[:300]}\nA: {assistant_text[:500]}"

    from tars.memory.vector import open_vector_memory

    vm = open_vector_memory(working_dir)
    vm.store(
        key=f"turn_{intent}",
        text=combined,
        source="auto_capture",
    )
    _log.debug("auto-captured turn to vector memory (intent=%s)", intent)
