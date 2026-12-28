"""Memory and post-turn lifecycle helpers for agent turns."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import closing
from contextvars import copy_context
from pathlib import Path
from typing import Any

from tars.memory.auto_capture import auto_capture_hook
from tars.memory.retrieval import retrieve_context
from tars.memory.store import open_event_store, open_fact_store
from tars.metrics import get_metrics
from tars.project.mapper import capture_project_knowledge

_log = logging.getLogger("tars.turn")
_CONSOLIDATE_EVERY = 5
_bootstrapped: set[str] = set()
_turn_counter: dict[str, int] = {}
_knowledge_slots = threading.BoundedSemaphore(1)
_consolidation_slots = threading.BoundedSemaphore(1)


def _working_dir(state: dict[str, Any]) -> str:
    return str(state.get("_turn_working_dir") or state.get("working_dir") or "")


def _run_in_background(slots: threading.BoundedSemaphore, label: str, work: Callable[[], None]) -> None:
    """Upkeep calls a model, so the user's turn never waits for it."""
    if not slots.acquire(blocking=False):
        _log.warning("%s: already running, skipping", label)
        return

    def run() -> None:
        try:
            work()
        except Exception:
            _log.exception("background %s failed", label)
        finally:
            slots.release()

    try:
        context = copy_context()
        threading.Thread(
            target=context.run, args=(run,), daemon=True, name="tars-" + label.replace(" ", "-"),
        ).start()
    except Exception:
        slots.release()
        _log.exception("could not start background %s", label)


def _consolidate_in_background(working_dir: str) -> None:
    from tars.memory.consolidate import consolidate

    def work() -> None:
        with closing(open_fact_store(working_dir)) as fact_store:
            consolidated = consolidate(open_event_store(working_dir), fact_store)
        get_metrics().record_consolidation(consolidated)

    _run_in_background(_consolidation_slots, "memory consolidation", work)


def _bootstrap_memory(working_dir: str) -> None:
    if working_dir in _bootstrapped:
        return
    _bootstrapped.add(working_dir)
    event_store = open_event_store(working_dir)
    events = event_store.read_all()
    if not events:
        return
    fact_store = open_fact_store(working_dir)
    existing = fact_store.list_all(limit=5)
    fact_store.close()
    if len(existing) >= 5:
        return
    _log.info(
        "bootstrapping memory: %d events, %d facts — running consolidation",
        len(events),
        len(existing),
    )
    _consolidate_in_background(working_dir)


def inject_memory_safe(state: dict[str, Any], user_text: str) -> None:
    try:
        working_dir = _working_dir(state)
        if not working_dir:
            return
        _bootstrap_memory(working_dir)
        fact_store = open_fact_store(working_dir)
        context = retrieve_context(fact_store, user_text, working_dir=working_dir)
        fact_store.close()
        if context:
            state["_memory_context"] = context
    except Exception:
        _log.exception("memory retrieval failed — continuing turn without memory")


def _record_event(state: dict[str, Any], user_text: str, intent: str) -> None:
    working_dir = _working_dir(state)
    if not working_dir:
        return
    event_store = open_event_store(working_dir)
    event_store.append(
        {
            "type": "turn",
            "intent": intent,
            "user_text": user_text[:500],
            "assistant_text": (state.get("assistant_text") or "")[:500],
            "review_text": (state.get("review_text") or "")[:200],
        }
    )


def _capture_knowledge(state: dict[str, Any]) -> None:
    working_dir = _working_dir(state)
    assistant_text = state.get("assistant_text") or ""
    tool_touched = list(state.get("_tool_touched_paths") or [])
    turn_id = state.get("_current_turn_id")
    if not working_dir or (len(assistant_text.strip()) < 50 and not tool_touched):
        return

    def capture() -> None:
        if not Path(working_dir).is_dir():
            _log.info("capture_knowledge: skipping (working_dir %s not present on server fs)", working_dir)
            return
        capture_project_knowledge(
            working_dir, assistant_text, tool_touched_paths=tool_touched or None,
            state=state, turn_id=turn_id,
        )

    _run_in_background(_knowledge_slots, "project knowledge capture", capture)


def _maybe_consolidate(state: dict[str, Any]) -> None:
    working_dir = _working_dir(state)
    if not working_dir:
        return
    _turn_counter[working_dir] = _turn_counter.get(working_dir, 0) + 1
    if _turn_counter[working_dir] % _CONSOLIDATE_EVERY != 0:
        return
    _log.info("auto-consolidating memory (every %d turns)", _CONSOLIDATE_EVERY)
    _consolidate_in_background(working_dir)


def run_post_turn(
    state: dict[str, Any],
    user_text: str,
    working_dir: str,
    hooks: Any,
    metrics: Any,
    *,
    intent: str = "agentic",
) -> None:
    try:
        from tars.agentic.context.session_summary import fire_session_summary_background

        fire_session_summary_background(state)
    except Exception:
        _log.exception("session summary background trigger failed")
    try:
        _record_event(state, user_text, intent)
    except Exception:
        _log.exception("event recording failed")
    try:
        hooks.fire_after_turn(state)
    except Exception:
        _log.exception("post-turn hook failed")
    try:
        hooks.emit_event(
            "turn.end",
            state,
            {
                "intent": intent,
                "user_text": user_text,
                "assistant_text": state.get("assistant_text") or "",
            },
        )
    except Exception:
        _log.exception("post-turn event hook failed")
    try:
        auto_capture_hook(state)
    except Exception:
        _log.exception("auto_capture_hook failed")
    try:
        _maybe_consolidate(state)
    except Exception:
        _log.exception("memory consolidation failed")
    if working_dir:
        try:
            metrics.save(working_dir)
        except Exception:
            _log.exception("metrics save failed")
