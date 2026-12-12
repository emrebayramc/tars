"""Bounded source-document and per-file mutation indexes for continuation packets."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tars.agentic.context.replay_compaction import compact_text_excerpt
from tars.agentic.evidence.evidence_outcomes import entry_fact, is_failure_entry
from tars.agentic.workspace.read_dedup import path_revision

DOCUMENT_LIMIT = 4
MUTATION_LIMIT = 3
MUTATION_PATH_LIMIT = 8


def _arguments(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        args = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return args if isinstance(args, dict) else {}


def _reference(entry: dict[str, Any]) -> str:
    call_id = compact_text_excerpt(str(entry.get("call_id") or ""), limit=120)
    return f"; retrieve: ManageEvidence(action='request', call_ids=[{call_id!r}])"


def documentation_index(chain: list[dict[str, Any]]) -> list[str]:
    """Index latest exact-URL receipts, not inferred conclusions or unseen archive text."""
    latest: dict[str, dict[str, Any]] = {}
    for entry in reversed(chain):
        if entry.get("name") != "WebFetch":
            continue
        url = _arguments(entry).get("url")
        if isinstance(url, str) and url:
            latest.setdefault(url, entry)
    if not latest:
        return []
    lines = [f"- documentation evidence ({min(len(latest), DOCUMENT_LIMIT)} of "
             f"{len(latest)} URLs; excerpts are source text, not verified conclusions):"]
    for url, entry in list(latest.items())[:DOCUMENT_LIMIT]:
        output = str(entry.get("output") or "")
        if is_failure_entry(entry):
            status, excerpt = "fetch failed", entry_fact(entry)
        elif not output.strip() or output.strip() == "(empty response)":
            status, excerpt = "empty response", "no documentation fact established"
        else:
            status = "fetched"
            # Do not index raw HTML or turn archive notices into documentation facts.
            visible = output.split("--- Complete HTML source", 1)[0].split("\n…(", 1)[0]
            if visible.startswith("Requested section #"):
                visible = visible.split("Readable HTML text", 1)[0]
            else:
                visible = visible.removeprefix(
                    "Readable HTML text (main/article preferred; navigation omitted):\n"
                )
            excerpt = compact_text_excerpt(visible, limit=360) or "no readable excerpt"
        lines.append(f"  - `{compact_text_excerpt(url, limit=320)}` — {status}; "
                     f"excerpt: {excerpt}{_reference(entry)}")
    return lines


def mutation_index(state: dict[str, Any], chain: list[dict[str, Any]]) -> list[str]:
    mutations = [entry for entry in reversed(chain) if entry.get("name") in {
        "MultiFileBulkStrReplace", "Write", "Delete",
    }]
    if not mutations:
        return []
    lines = ["- changes (per-file current revisions; failed calls are attempts only):"]
    cwd = str(state.get("working_dir") or "")
    for entry in mutations[:MUTATION_LIMIT]:
        args = _arguments(entry)
        if entry.get("name") == "MultiFileBulkStrReplace":
            files = args.get("files")
            paths = [f.get("path") for f in files if isinstance(f, dict)] \
                if isinstance(files, list) else []
        else:
            paths = [args.get("path") or args.get("file_path")]
        paths = list(dict.fromkeys(p for p in paths if isinstance(p, str) and p))
        failed = is_failure_entry(entry)
        status = "attempted via" if failed else "via"
        for path in paths[:MUTATION_PATH_LIMIT] or [""]:
            resolved = str((Path(cwd) / path).resolve()) if path else ""
            try:
                display = str(Path(resolved).relative_to(Path(cwd).resolve())) if path else ""
            except ValueError:
                display = path
            revision = path_revision(state, resolved) if path else "unavailable"
            label = compact_text_excerpt(display, limit=320) or "(path not captured)"
            lines.append(f"  - `{label}` "
                         f"{status} {entry.get('name')}; current revision {revision}; "
                         f"{entry_fact(entry)}{_reference(entry)}")
        if len(paths) > MUTATION_PATH_LIMIT:
            lines.append(f"  - {len(paths) - MUTATION_PATH_LIMIT} additional paths omitted"
                         f"{_reference(entry)}")
    return lines
