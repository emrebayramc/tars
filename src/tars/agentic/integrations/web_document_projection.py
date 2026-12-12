"""Section-aware projections of archived HTML, shared by local and IDE WebFetch."""
from __future__ import annotations

from typing import Any

from tars.agentic.context.replay_compaction import compact_text_excerpt
from tars.agentic.integrations.web_fetch import HtmlTextExtractor

SOURCE_MARKER = "\n\n--- Complete HTML source (not truncated) ---\n"


def project_web_document(result: str, limit: int, *, state: dict[str, Any],
                         cwd: str, call_id: str) -> str | None:
    """Keep late sections discoverable without claiming all text fits the model budget."""
    from tars.agentic.context.replay_evidence import _persist_tool_output_artifact

    if SOURCE_MARKER not in result:
        return None
    visible, raw = result.split(SOURCE_MARKER, 1)
    parser = HtmlTextExtractor()
    parser.feed(raw)
    parser.close()
    if not parser.headings:
        return None
    # Non-overlapping heading spans retain every readable section, including nested ones.
    spans = [0, *(index for index, _ in parser.headings), len(parser.parts)]
    records = []
    archive_lines = []
    for start, end in zip(spans, spans[1:]):
        text = "".join(parser.parts[start:end]).strip()
        if not text:
            continue
        heading = compact_text_excerpt(text.splitlines()[0], limit=120)
        first = len(archive_lines) + 1
        archive_lines.extend(text.splitlines())
        last = len(archive_lines)
        archive_lines.append("")
        records.append((heading, first, last, text))
    if not records:
        return None
    archive = _persist_tool_output_artifact(
        state, output="\n".join(archive_lines), cwd=cwd, call_id=f"{call_id}-sections",
    )
    if not archive:
        return None
    header = ("WebFetch section projection (excerpts, not complete documentation).\n"
              f"All {len(records)} readable sections are archived at {archive}. "
              "Use Grep there for an omitted heading or Read with the listed line range; "
              "no refetch is needed.\n")
    section = (visible.split("Readable HTML text", 1)[0].rstrip()
               if visible.startswith("Requested section #") else "")
    # Reduce the outline before cutting requested evidence; snippets use only
    # the space left after the requested section and selected outline.
    for count in (len(records), min(32, len(records)), min(8, len(records)), 1):
        indices = sorted({round(i * (len(records) - 1) / max(1, count - 1))
                          for i in range(count)})
        lines = [f"- {records[i][0]} — lines {records[i][1]}-{records[i][2]}" for i in indices]
        label = f"Section outline ({len(indices)} of {len(records)}):\n"
        remaining = limit - len(header) - len(label) - sum(len(line) + 1 for line in lines)
        if remaining < 0:
            continue
        section_text = section + "\n" if section else ""
        if len(section_text) > remaining:
            if count != 1:
                continue
            notice = ("\nRequested section excerpt only; omitted text remains in "
                      "the searchable section archive above.\n")
            excerpt_budget = remaining - len(notice)
            if excerpt_budget < 0:
                continue
            excerpt = (compact_text_excerpt(section, limit=excerpt_budget)
                       if excerpt_budget > 0 else "")
            section_text = excerpt + notice
        remaining -= len(section_text)
        snippet_size = min(500, remaining // max(1, len(lines)) - 12)
        if snippet_size >= 40:
            lines = [line + "; excerpt: " + compact_text_excerpt(records[i][3], limit=snippet_size)
                     for line, i in zip(lines, indices, strict=True)]
        return header + section_text + label + "\n".join(lines)
    return None
