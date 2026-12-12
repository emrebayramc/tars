#!/usr/bin/env python3
"""Reconstruct TARS `instructions` + `_build_input` / `_build_iteration_input` from a session export JSON.

Usage (from repo root, with `PYTHONPATH=src`):
  curl -sS -H "Authorization: Bearer $TARS_API_KEY" \\
    "$TARS_REMOTE_URL/api/sessions/export/<session_id>" -o scratch/session.json
  PYTHONPATH=src python3 scripts/dump_session_prompt_from_export.py scratch/session.json -o scratch/prompt.txt

Export files omit in-flight `_turn_function_chain`; iteration replay will be empty unless you merge live state.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from tars.agentic.context.history_input import _build_input
from tars.agentic.context.instructions import _build_instructions
from tars.agentic.context.iteration_input import _build_iteration_input
from tars.server.chat_state import _new_state
from tars.working_memory import inject_working_memory_snapshot


def _last_user_text(history: list) -> str:
    for m in reversed(history):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            return c
        return json.dumps(c, ensure_ascii=False)
    return ""


def _digest_items(items: list, *, limit: int) -> str:
    lines: list[str] = []
    for i, it in enumerate(items[:limit]):
        role = it.get("role", "")
        c = it.get("content", "")
        if isinstance(c, str):
            preview = c[:400].replace("\n", "\\n")
            if len(c) > 400:
                preview += f" …({len(c)} chars total)"
        else:
            preview = json.dumps(c, ensure_ascii=False)[:400] + "…"
        lines.append(f"  [{i}] role={role!r} content_preview={preview!r}")
    if len(items) > limit:
        lines.append(f"  … {len(items) - limit} more items")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("export_json", type=Path, help="Path to /api/sessions/export JSON")
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument(
        "--user-message",
        default="",
        help="Override last user text from history (default: last user message in export)",
    )
    args = ap.parse_args()

    data = json.loads(args.export_json.read_text(encoding="utf-8"))
    wd = (data.get("working_dir") or "").strip() or "/tmp"
    state = _new_state(working_dir=wd, language="en")
    for k, v in data.items():
        state[k] = v

    hist = state.get("history") or []
    last_user = args.user_message.strip() or _last_user_text(hist)
    inject_working_memory_snapshot(state)

    instructions = _build_instructions(state, last_user)
    input_items = _build_input(state, last_user)
    iter_input = _build_iteration_input(state, last_user)

    parts = [
        "=" * 80,
        "TARS reconstructed prompt dump (from persisted session export)",
        f"Session: {data.get('session_id')}",
        f"working_dir: {data.get('working_dir')}",
        "NOTE: Export does NOT include in-flight _turn_function_chain.",
        "      _build_iteration_input uses replay=[] unless live server state is merged.",
        "",
        "User text used for rebuild:",
        "-" * 40,
        last_user if len(last_user) < 80_000 else last_user[:80_000] + "\n… [truncated]",
        "",
        f"INSTRUCTIONS (len={len(instructions)} chars)",
        "=" * 80,
        instructions,
        "",
        f"_build_input (count={len(input_items)})",
        "=" * 80,
        _digest_items(input_items, limit=30),
        "",
        f"_build_iteration_input (count={len(iter_input)})",
        "=" * 80,
        _digest_items(iter_input, limit=35),
    ]
    args.output.write_text("\n".join(parts), encoding="utf-8")


if __name__ == "__main__":
    main()
