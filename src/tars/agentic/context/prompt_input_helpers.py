from __future__ import annotations

from pathlib import Path
from typing import Any


def load_project_rules(cwd: str, state: dict[str, Any] | None = None) -> str:
    from tars.agentic.workspace.checkout_executor import uses_remote_checkout

    state = state or {}
    unavailable = state.get("_workspace_guidance_unavailable") or {}
    files = state.get("_workspace_files") or {}
    local = not uses_remote_checkout(state) and Path(cwd).is_dir()
    for name in ("rules.md", "common_rules.md"):
        relative = f".tars/{name}"
        if relative in unavailable:
            return ""
        if local:
            rules_path = Path(cwd) / relative
            content = rules_path.read_text(encoding="utf-8") if rules_path.is_file() else ""
        else:
            content = files.get(relative) or ""
        if content.strip():
            return content.strip()
    return ""


def format_ide_context(ide_ctx: dict[str, Any]) -> str:
    lines: list[str] = []
    active = ide_ctx.get("active_file")
    if active:
        af_line = (
            f"Active file: {active['path']} "
            f"({active.get('language', '?')}, {active.get('line_count', '?')} lines)"
        )
        vr = active.get("visible_range")
        if vr:
            af_line += f", viewing lines {vr['start']}-{vr['end']}"
        cursor = active.get("cursor_line")
        if cursor:
            af_line += f", cursor at line {cursor}"
        lines.append(af_line)

        selected = active.get("selected_text")
        if selected:
            sel_range = active.get("selection_range", {})
            lines.append(f"Selected text (lines {sel_range.get('start_line', '?')}-{sel_range.get('end_line', '?')}):")
            lines.append(selected)
        elif active.get("selected_text_truncated"):
            sel_range = active.get("selection_range", {})
            lines.append(
                f"Selected text (lines {sel_range.get('start_line', '?')}-{sel_range.get('end_line', '?')}, truncated):"
            )
            lines.append(active["selected_text_truncated"])

    open_files = ide_ctx.get("open_files")
    if open_files:
        lines.append(f"Open files: {', '.join(open_files)}")

    recent = ide_ctx.get("recently_viewed_files")
    if recent:
        lines.append(f"Recently viewed: {', '.join(recent)}")

    diags = ide_ctx.get("diagnostics")
    if diags:
        lines.append("Diagnostics (errors/warnings):")
        for diag in diags:
            lines.append(f"  {diag['path']}:{diag['line']} [{diag['severity']}] {diag['message']}")

    terminals = ide_ctx.get("terminals")
    if terminals:
        term_parts = []
        for term in terminals:
            label = term.get("name", "?")
            if term.get("active"):
                label += " (active)"
            term_parts.append(label)
        lines.append(f"Terminals: {', '.join(term_parts)}")

    return "\n".join(lines)
