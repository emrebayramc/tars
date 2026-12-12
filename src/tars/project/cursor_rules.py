"""Loaders for workspace-level agent guidance that TARS should treat as first-class context.

Covers `AGENTS.md` plus `.tars/rules.md` / supplemental `.tars/*.md` indexes.
"""

from __future__ import annotations

import logging
from pathlib import Path

_log = logging.getLogger(__name__)

_ROOT_DOC_NAMES: tuple[str, ...] = ("AGENTS.md",)


def load_root_agent_docs_from_files(files: dict[str, str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name in _ROOT_DOC_NAMES:
        text = (files.get(name) or "").strip()
        if not text:
            continue
        out.append((name, text))
        _log.info("loaded root agent doc from client payload: %s (%d chars)", name, len(text))
    return out


def load_root_agent_docs(working_dir: str) -> list[tuple[str, str]]:
    root = Path(working_dir)
    out: list[tuple[str, str]] = []
    for name in _ROOT_DOC_NAMES:
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            continue
        out.append((name, text))
        _log.info("loaded root agent doc: %s (%d chars)", name, len(text))
    return out


def project_reminders_from_files(files: dict[str, str]) -> str:
    return (files.get(".tars/REMINDERS.md") or "").strip()


_TARS_ALWAYS_LOADED = {"rules.md", "common_rules.md", "REMINDERS.md"}


def load_tars_supplemental_docs(
    working_dir: str, ws_files: dict[str, str] | None = None
) -> list[tuple[str, str]]:
    """Return (stem, relpath) for every .tars/*.md that isn't always-loaded."""
    out: list[tuple[str, str]] = []
    if ws_files:
        for relpath in sorted(ws_files):
            norm = relpath.replace("\\", "/")
            if not norm.startswith(".tars/") or not norm.endswith(".md"):
                continue
            if Path(norm).name in _TARS_ALWAYS_LOADED:
                continue
            out.append((Path(norm).stem, norm))
    else:
        tars_dir = Path(working_dir) / ".tars"
        if tars_dir.is_dir():
            for p in sorted(tars_dir.glob("*.md")):
                if p.name in _TARS_ALWAYS_LOADED:
                    continue
                out.append((p.stem, str(p)))
    return out


def format_tars_doc_index(docs: list[tuple[str, str]]) -> str:
    if not docs:
        return ""
    lines = ["Available .tars docs (read with Read when relevant):"]
    for stem, path in docs:
        lines.append(f"- {stem}: {path}")
    return "\n".join(lines)


def format_root_docs_block(docs: list[tuple[str, str]]) -> str:
    if not docs:
        return ""
    sections: list[str] = []
    for name, text in docs:
        sections.append(f"### {name}\n{text}")
    return "\n\n".join(sections)
