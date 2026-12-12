import logging
import os
from typing import Any

from tars import model_provider
from tars.agentic.model.model_catalog import default_model
from tars.llm_utils import (
    completion_kwargs_for_model,
    is_reasoning_model,
    sampling_kwargs_for_model,
)
from tars.memory.store import EventStore, FactStore

_log = logging.getLogger("tars.memory.consolidate")
_MAX_EVENTS_PER_BATCH = 50


def _model_name() -> str:
    return (os.environ.get("TARS_MEMORY_MODEL") or "").strip() or default_model()


def _extract_facts_prompt(events_text: str) -> str:
    return (
        "You are a memory consolidation agent for TARS.\n"
        "Given the following conversation events, extract key facts worth remembering.\n"
        "Output one fact per line in the format: KEY: VALUE\n"
        "KEY should be a short identifier (e.g. 'user_preference', 'project_tech_stack', 'bug_fix_pattern').\n"
        "VALUE should be a concise statement.\n"
        "PRIORITIZE project-structural knowledge:\n"
        "- Critical file paths and directories (e.g. 'prediction_system_path: src/predictions/')\n"
        "- Architecture patterns (e.g. 'billing_db: uses PostgreSQL with alembic migrations')\n"
        "- Key scripts and entry points (e.g. 'analysis_script: scripts/analyze_events.py')\n"
        "- Database tables and schemas mentioned\n"
        "- External services and integrations (AWS, APIs, etc.)\n"
        "Also extract user preferences, recurring patterns, and error-fix relationships.\n"
        "Skip greetings, confirmations, and routine exchanges.\n"
        "If there are no meaningful facts, output: NONE\n"
        f"\n=== EVENTS ===\n{events_text}\n"
    )


def consolidate(event_store: EventStore, fact_store: FactStore) -> int:
    events = event_store.read_all()
    if not events:
        _log.info("no events to consolidate")
        return 0

    batch = events[-_MAX_EVENTS_PER_BATCH:]
    events_text = "\n".join(
        f"[{e.get('ts', '?')}] {e.get('type', '?')}: {_summarize_event(e)}"
        for e in batch
    )

    model = _model_name()
    _log.info("consolidating %d events with %s", len(batch), model)

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "user", "content": _extract_facts_prompt(events_text)},
        ],
        **sampling_kwargs_for_model(model, temperature=0.2),
        **completion_kwargs_for_model(
            model,
            short_output_tokens=1000,
            reasoning_effort="low" if is_reasoning_model(model) else "minimal",
            reasoning_completion_tokens=4096,
        ),
        "drop_params": True,
    }

    resp = model_provider.completion(**kwargs)
    content = (resp.choices[0].message.content or "").strip()
    if not content or content.upper() == "NONE":
        _log.info("no facts extracted")
        return 0

    count = 0
    for line in content.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower().replace(" ", "_")
        value = value.strip()
        if key and value:
            fact_store.upsert(key, value, source="consolidation")
            count += 1

    _log.info("consolidated %d facts", count)
    return count


def _summarize_event(event: dict) -> str:
    etype = event.get("type", "")
    if etype == "turn":
        user = (event.get("user_text") or "")[:100]
        assistant = (event.get("assistant_text") or "")[:100]
        intent = event.get("intent") or ""
        return f"[{intent}] user: {user} | assistant: {assistant}"
    if etype == "exception":
        return (event.get("summary") or "")[:200]
    return str(event)[:200]
