from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

_log = logging.getLogger("tars.agentic")

_SAVE_RULE_SUCCESS_TEMPLATE = (
    "Rule '{title}' saved to .tars/rules.md. It will be auto-loaded in future sessions."
)


def _drop_superseded_sections(
    existing: str, supersedes: list[str] | None
) -> tuple[str, list[str], list[str]]:
    """Remove sections named in `supersedes` from `existing` markdown.

    Returns (trimmed_markdown, matched_titles, missing_titles). Matching is
    case-insensitive on the section header. `missing_titles` is reported so the
    caller can tell the agent when a consolidation request named a title that
    doesn't exist — the agent is the reasoner here, so silent no-ops would
    hide its mistakes.
    """
    if not supersedes:
        return existing, [], []
    titles_clean = [t.strip() for t in supersedes if isinstance(t, str) and t.strip()]
    if not titles_clean:
        return existing, [], []
    if not existing:
        return existing, [], titles_clean

    wanted_lower = {t.lower() for t in titles_clean}
    sections = re.split(r"(?=^## )", existing, flags=re.MULTILINE)
    kept_sections: list[str] = []
    matched_lower: set[str] = set()
    for section in sections:
        header_match = re.match(r"##\s+(.+?)(?:\n|$)", section)
        if header_match is None:
            kept_sections.append(section)
            continue
        header_text = header_match.group(1).strip().lower()
        if header_text in wanted_lower:
            matched_lower.add(header_text)
            continue
        kept_sections.append(section)

    matched_titles = [t for t in titles_clean if t.lower() in matched_lower]
    missing_titles = [t for t in titles_clean if t.lower() not in matched_lower]
    return "".join(kept_sections), matched_titles, missing_titles


def _merge_save_rule(
    title: str,
    rule: str,
    existing: str,
    supersedes: list[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Pure merge: optionally drop `supersedes` sections, then upsert `## {title}`.

    Returns (new_markdown, superseded_titles, missing_supersedes). Callers render
    `missing_supersedes` back to the model so a misnamed consolidation attempt
    surfaces instead of silently vanishing.
    """
    trimmed, superseded_titles, missing_titles = _drop_superseded_sections(existing, supersedes)
    title_stripped = title.strip()
    normalized_title = title_stripped.lower()
    if f"## {title_stripped}" in trimmed:
        sections = re.split(r"(?=^## )", trimmed, flags=re.MULTILINE)
        updated_sections: list[str] = []
        replaced = False
        for section in sections:
            if section.strip().lower().startswith(f"## {normalized_title}"):
                updated_sections.append(f"## {title_stripped}\n\n{rule.strip()}\n\n")
                replaced = True
            else:
                updated_sections.append(section)
        if not replaced:
            updated_sections.append(f"## {title_stripped}\n\n{rule.strip()}\n\n")
        return "".join(updated_sections), superseded_titles, missing_titles
    if not trimmed:
        return f"## {title_stripped}\n\n{rule.strip()}\n\n", superseded_titles, missing_titles
    prefix = trimmed.rstrip() + "\n\n"
    return (
        f"{prefix}## {title_stripped}\n\n{rule.strip()}\n\n",
        superseded_titles,
        missing_titles,
    )


def _render_save_rule_result(
    title: str, superseded: list[str], missing: list[str]
) -> str:
    lines = [_SAVE_RULE_SUCCESS_TEMPLATE.format(title=title.strip())]
    if superseded:
        lines.append("Consolidated: deleted superseded section(s) " + ", ".join(f"'{t}'" for t in superseded) + ".")
    if missing:
        lines.append(
            "WARNING: supersedes titles not found in .tars/rules.md: "
            + ", ".join(f"'{t}'" for t in missing)
            + ". Titles are matched case-insensitively against `## <title>` headers — "
            "re-check the existing rule headers and retry if you intended to delete them."
        )
    return " ".join(lines)


def _exec_save_rule(
    title: str, rule: str, cwd: str, supersedes: list[str] | None = None
) -> str:
    rules_path = Path(cwd) / ".tars" / "rules.md"
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    existing = rules_path.read_text(encoding="utf-8") if rules_path.exists() else ""
    new_content, superseded, missing = _merge_save_rule(title, rule, existing, supersedes)
    rules_path.write_text(new_content, encoding="utf-8")
    _log.info(
        "saved rule '%s' to %s (superseded=%s, missing=%s)",
        title, rules_path, superseded, missing,
    )
    return _render_save_rule_result(title, superseded, missing)


def _build_remote_save_rule_write(
    title: str,
    rule: str,
    state: dict[str, Any] | None,
    supersedes: list[str] | None = None,
) -> tuple[str | None, str]:
    """Return (merged_content, user_visible_result) for a remote save_rule.

    Reads the current `.tars/rules.md` from the client-shipped workspace snapshot
    (`state["_workspace_files"]`), merges the new rule, and also updates the
    snapshot so later save_rule calls in the same turn see the new version. The
    actual disk write happens on the client via a synthesized write_file bridge
    call — this function only prepares the payload.
    """
    files = (state or {}).get("_workspace_files") or {}
    if not isinstance(files, dict):
        files = {}
    unavailable = (state or {}).get("_workspace_guidance_unavailable") or {}
    if ".tars/rules.md" in unavailable:
        return None, (
            "ERROR: SaveRule needs complete current .tars/rules.md before merging. "
            "No write executed; retrieve the complete source first. "
            + unavailable[".tars/rules.md"]
        )
    existing = files.get(".tars/rules.md") or ""
    merged, superseded, missing = _merge_save_rule(title, rule, existing, supersedes)
    files[".tars/rules.md"] = merged
    if state is not None:
        state["_workspace_files"] = files
    _log.info(
        "save_rule (remote): bridging '%s' to client write_file .tars/rules.md "
        "(%d -> %d chars, superseded=%s, missing=%s)",
        title.strip(), len(existing), len(merged), superseded, missing,
    )
    return merged, _render_save_rule_result(title, superseded, missing)


def _build_remote_save_project_context_write(
    args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
    *,
    call_id: str | None = None,
) -> tuple[str | None, str]:
    """Return (context_json, user_visible_result) for remote SaveProjectContext.

    The backend cannot write the user's local `.tars/context.json` directly in
    remote mode. Build the next JSON body from the client-shipped workspace
    snapshot in the caller's staging state, then bridge a Write to the IDE.
    The batch publishes the snapshot to the live state only after success.
    """
    from tars.agentic.context.project_context_tools import load_project_context, update_project_note
    from tars.project.context_snapshot import ProjectContextError, store_context_snapshot

    try:
        ctx = load_project_context(cwd, state)
        success = update_project_note(ctx, args, state, call_id)
    except ProjectContextError as exc:
        return None, f"ERROR: {exc}"

    merged = json.dumps(asdict(ctx), indent=2)
    if state is not None:
        store_context_snapshot(state, merged)
    return merged, success


def _exec_save_project_context(
    operation: str,
    note_id: str,
    cwd: str,
    *,
    text: str = "",
    paths: list[str] | None = None,
    supersedes: list[str] | None = None,
    kind: str | None = None,
    scope: str | None = None,
    state: dict[str, Any] | None = None,
    call_id: str | None = None,
) -> str:
    from tars.agentic.context.project_context_tools import update_project_note
    from tars.project.context import ProjectContext
    from tars.project.context_snapshot import ProjectContextError, store_context_snapshot

    args = {
        "operation": operation, "id": note_id, "text": text, "supersedes": supersedes,
        **({"paths": paths} if paths is not None else {}),
        **({"kind": kind} if kind is not None else {}),
        **({"scope": scope} if scope is not None else {}),
    }
    try:
        ctx = ProjectContext.load(cwd)
        result = update_project_note(ctx, args, state, call_id)
    except ProjectContextError as exc:
        return f"ERROR: {exc}"
    ctx.save()
    if state is not None:
        store_context_snapshot(state, json.dumps(asdict(ctx)))
    return result
