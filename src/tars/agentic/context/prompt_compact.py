from __future__ import annotations

import re

_INDEX_MAX_LINES = 80
_INDEX_LINE_MAX_CHARS = 120
_MIN_PREFIX_CHARS = 1000
_INDEX_OPEN = "<omitted_heading_index>"
_INDEX_CLOSE = "</omitted_heading_index>"
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t]+\S")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _heading_lines(text: str) -> list[str]:
    """Collect ATX headings outside fenced blocks, so `#` comments are ignored."""
    headings: list[str] = []
    fence: str | None = None
    for raw in text.splitlines():
        fence_match = _FENCE_RE.match(raw)
        if fence_match:
            marker = fence_match.group(1)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is not None or not _HEADING_RE.match(raw):
            continue
        line = raw.strip()
        if len(line) > _INDEX_LINE_MAX_CHARS:
            line = line[: _INDEX_LINE_MAX_CHARS - 1].rstrip() + "…"
        headings.append(line)
    return headings


def _index_block(headings: list[str], budget: int) -> str:
    """Render as many headings as fit the budget, or nothing when none fit."""
    overhead = len(f"\n\n{_INDEX_OPEN}\n\n{_INDEX_CLOSE}")
    if not headings or budget <= overhead:
        return ""
    kept: list[str] = []
    used = 0
    for heading in headings[:_INDEX_MAX_LINES]:
        if used + len(heading) + 1 + overhead > budget:
            break
        kept.append(heading)
        used += len(heading) + 1
    if not kept:
        return ""
    omitted = len(headings) - len(kept)
    if omitted:
        marker = f"… {omitted} more heading(s) omitted"
        while kept and used + len(marker) + 1 + overhead > budget:
            dropped = kept.pop()
            used -= len(dropped) + 1
            omitted += 1
            marker = f"… {omitted} more heading(s) omitted"
        if not kept:
            return ""
        kept.append(marker)
    return f"\n\n{_INDEX_OPEN}\n" + "\n".join(kept) + f"\n{_INDEX_CLOSE}"


def compact_prompt_block(text: str, *, max_chars: int, source_hint: str) -> str:
    """Shrink an always-on prompt block to a prefix plus a heading index.

    The result never exceeds ``max_chars``: the heading index is bounded and is
    sacrificed before the opening excerpt, so compaction cannot grow the block.
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return text

    notice = (
        "COMPACTED for token efficiency: this always-on block was "
        f"{len(text)} chars; showing the opening excerpt plus a heading index. "
        f"Full source: {source_hint}. Read the relevant source file before relying "
        "on details not shown here."
    )
    ellipsis = "\n..."
    if len(notice) + len(ellipsis) >= max_chars:
        return f"COMPACTED: {len(text)} chars omitted. Full source: {source_hint}."[:max_chars]

    body_budget = max_chars - len(notice) - len("\n\n") - len(ellipsis)
    index_budget = min(body_budget - _MIN_PREFIX_CHARS, max_chars // 3)
    index_block = _index_block(_heading_lines(text), index_budget)
    prefix = text[: body_budget - len(index_block)].rstrip()
    return f"{notice}\n\n{prefix}{ellipsis}{index_block}"
