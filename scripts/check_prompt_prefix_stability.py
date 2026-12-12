"""Rebuild the FULL per-iteration LLM input from a session export and report
where the prompt prefix first diverges between consecutive iterations.

`check_replay_prefix_stability.py` only covers the tool-replay items. Prompt
caching keys on the whole serialized prefix, so a mutation anywhere before the
replay block (instructions, session summary, history tail, ACTIVE TASK banner)
voids the cache for everything behind it.

Usage:
    python scripts/check_prompt_prefix_stability.py <session_export.json> <turn_id>
"""

from __future__ import annotations

import json
import sys
from typing import Any

from tars.agentic.context.iteration_input import _build_iteration_input


def _serialize(items: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in items]


def _first_divergence(previous: list[str], current: list[str]) -> tuple[int, int]:
    """(index of first differing item, chars of identical prefix)."""
    chars = 0
    for index, (old, new) in enumerate(zip(previous, current)):
        if old != new:
            return index, chars
        chars += len(old)
    return len(previous), chars


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    export_path, turn_id = sys.argv[1], sys.argv[2]
    with open(export_path, encoding="utf-8") as handle:
        export = json.load(handle)

    chain = export["tool_evidence_by_turn"][turn_id]
    turn = next(
        (t for t in export.get("turns", []) if str(t.get("turn_id")) == str(turn_id)),
        {},
    )
    user_text = str(turn.get("user_text") or "Continue")

    state: dict[str, Any] = {
        "_turn_function_chain": [],
        "working_dir": export.get("working_dir", ""),
        "history": export.get("history") or [],
        "session_id": export.get("session_id", ""),
        "_current_turn_id": turn.get("turn_id"),
    }

    previous: list[str] = []
    print(f"{'iter':>5}{'items':>7}{'prompt_KB':>11}{'diverge_at':>12}{'stable_KB':>11}{'stable_%':>10}")
    worst: list[tuple[int, float]] = []
    for index, entry in enumerate(chain, start=1):
        state["_turn_function_chain"].append(entry)
        current = _serialize(_build_iteration_input(state, user_text))
        total = sum(len(item) for item in current)
        item_index, stable = _first_divergence(previous, current)
        share = (stable / total * 100) if total else 0.0
        if previous:
            worst.append((index, share))
            if index % 10 == 0 or index == len(chain) or share < 50:
                print(
                    f"{index:>5}{len(current):>7}{total / 1000:>11.0f}"
                    f"{item_index:>12}{stable / 1000:>11.0f}{share:>9.1f}%"
                )
        previous = current

    if worst:
        avg = sum(s for _, s in worst) / len(worst)
        bad = [i for i, s in worst if s < 90]
        print(f"\nmean cacheable prefix: {avg:.1f}%")
        print(f"iterations below 90% : {len(bad)} / {len(worst)}  {bad[:20]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
