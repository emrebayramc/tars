from __future__ import annotations

import json
import re
from typing import Any


def compact_text_excerpt(text: str, *, limit: int = 240) -> str:
    compact = re.sub(r"\s+", " ", text or "").strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def extract_output_facts(text: str, *, limit: int = 4) -> list[str]:
    facts: list[str] = []
    seen: set[str] = set()
    priority_re = re.compile(
        r"\b(error|failed|failure|warning|passed|success|created|updated|deleted|blocked|timeout)\b",
        re.IGNORECASE,
    )
    candidates = [line.strip() for line in (text or "").splitlines() if line.strip()]
    prioritized = [line for line in candidates if priority_re.search(line)]
    for line in prioritized or candidates:
        fact = compact_text_excerpt(line, limit=160)
        if not fact or fact in seen:
            continue
        seen.add(fact)
        facts.append(fact)
        if len(facts) >= limit:
            break
    return facts


def summarize_compacted_args(entry: dict[str, Any], *, limit: int = 280) -> str:
    try:
        parsed = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        parsed = None
    if not isinstance(parsed, dict) or not parsed:
        label = str(entry.get("label") or entry.get("name") or "")
        return compact_text_excerpt(label, limit=limit)

    summary: dict[str, Any] = {}
    for key in sorted(parsed)[:8]:
        value = parsed.get(key)
        if isinstance(value, str):
            summary[key] = compact_text_excerpt(value, limit=80)
        elif isinstance(value, (int, float, bool)) or value is None:
            summary[key] = value
        elif isinstance(value, list):
            summary[key] = f"list[{len(value)}]"
        elif isinstance(value, dict):
            summary[key] = f"object[{len(value)}]"
        else:
            summary[key] = type(value).__name__

    rendered = json.dumps(summary, ensure_ascii=False)
    if len(rendered) <= limit:
        return rendered
    return rendered[: limit - 1].rstrip() + "…"
