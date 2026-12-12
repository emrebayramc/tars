from __future__ import annotations

import json
from typing import Any


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def normalize(text: str) -> str:
    text = (text or "").lower()
    out: list[str] = []
    for ch in text:
        if ch.isalnum() or ch.isspace() or ch in "çğıöşü":
            out.append(ch)
    return " ".join("".join(out).split())


def append_recent_context_block(text: str, history: list[dict[str, str]] | None) -> str:
    if history is None:
        history = []

    pairs: list[tuple[str, str]] = []
    pending_user: str | None = None

    for msg in reversed(history):
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        if not content:
            continue

        if role == "assistant":
            if pending_user is None:
                pairs.append(("", content))
            else:
                pairs.append((pending_user, content))
                pending_user = None
        elif role == "user":
            if pending_user is None:
                pending_user = content

        if len(pairs) >= 3:
            break

    if pending_user is not None and len(pairs) < 3:
        pairs.append((pending_user, ""))

    pairs.reverse()

    lines: list[str] = ["[dim]Context[/dim]"]
    for u, a in pairs:
        if u:
            lines.append(f"[dim]U:[/dim] {u}")
        if a:
            lines.append(f"[dim]A:[/dim] {a}")

    block = "\n".join(lines[:7])
    base = (text or "").rstrip()
    if not base:
        return block
    return base + "\n\n" + block

