"""Replay a recorded tool chain through the real replay builder and report
prompt-prefix stability.

Prompt caching only pays off when the serialized replay is append-only: the
items in front of the newest one must be byte-identical to the previous
iteration. This walks an exported session's tool chain one iteration at a time
and reports, per iteration, the packet size and how much of the previous
packet survived as an exact prefix.

Usage:
    python scripts/check_replay_prefix_stability.py <session_export.json> <turn_id>
"""

from __future__ import annotations

import json
import sys
from typing import Any

from tars.agentic.context.replay_evidence import format_function_chain_replay


def _serialize(items: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in items]


def _common_prefix_chars(previous: list[str], current: list[str]) -> int:
    total = 0
    for old, new in zip(previous, current):
        if old != new:
            break
        total += len(old)
    return total


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    export_path, turn_id = sys.argv[1], sys.argv[2]
    with open(export_path, encoding="utf-8") as handle:
        export = json.load(handle)

    chain = export["tool_evidence_by_turn"][turn_id]
    state: dict[str, Any] = {"_turn_function_chain": [], "working_dir": export["working_dir"]}

    previous: list[str] = []
    reused_total = 0
    packet_total = 0
    print(f"{'iter':>5}{'entries':>9}{'packet_KB':>12}{'cacheable_prefix_%':>20}")
    for index, entry in enumerate(chain, start=1):
        state["_turn_function_chain"].append(entry)
        current = _serialize(format_function_chain_replay(state))
        packet = sum(len(item) for item in current)
        reused = _common_prefix_chars(previous, current)
        packet_total += packet
        reused_total += reused
        if index % 10 == 0 or index == len(chain):
            share = reused / packet * 100
            print(f"{index:>5}{len(current) // 2:>9}{packet / 1000:>12.0f}{share:>20.1f}")
        previous = current

    print()
    print(f"total serialized input   : {packet_total / 1_000_000:.1f} M chars")
    print(f"reusable (cacheable) part: {reused_total / packet_total * 100:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
