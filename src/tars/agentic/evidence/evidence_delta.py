"""Evidence updates use an accepted baseline, never a prepared-request baseline."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from tars.agentic.evidence.evidence_outcomes import _retry_key, is_failure_entry
from tars.agentic.evidence.tool_evidence_ref import tool_evidence_ref
from tars.agentic.workspace.read_evidence import current_read_call_ids, read_entry_is_current
from tars.runtime_context import turn_scratch


def _snapshot(state: dict[str, Any], packet: str) -> dict[str, Any]:
    chain = [e for e in state.get("_turn_function_chain") or []
             if isinstance(e, dict) and e.get("call_id")]
    current_ids = current_read_call_ids(state)
    reads = {str(e["call_id"]): read_entry_is_current(state, e, current_ids=current_ids)
             for e in chain if e.get("name") == "Read"}
    latest = {}
    for entry in chain:
        key = json.dumps(_retry_key(entry))
        latest[key] = {"call_id": str(entry["call_id"]), "failed": is_failure_entry(entry)}
    return {"packet": packet, "reads": reads, "outcomes": latest}


def _projection_lines(packet: str) -> list[str]:
    # Retain section headings beside changed child lines, not only bare excerpts.
    section = ""
    lines = []
    for line in packet.splitlines()[1:]:
        if line.startswith("- "):
            section = line
        lines.append(f"{section}\n{line}" if line.startswith("  ") else line)
    return lines


def prepare_evidence_update(
    state: dict[str, Any], packet: str, *, full: bool,
) -> str:
    current = _snapshot(state, packet)
    accepted = state.get("_accepted_evidence_snapshot")
    if full or not isinstance(accepted, dict):
        content = packet
    else:
        events = []
        for call_id, was_current in accepted["reads"].items():
            if was_current and not current["reads"].get(call_id):
                events.append(
                    f"- invalidated read {tool_evidence_ref(call_id)} ({call_id}): "
                    "no longer current. Do not cite this receipt as completion evidence; "
                    "use a current Read or another observation that proves the criterion."
                )
        for key, old in accepted["outcomes"].items():
            new = current["outcomes"].get(key)
            if old["failed"] and new and not new["failed"]:
                events.append(f"- resolved failure {old['call_id']}: successful equivalent "
                              f"receipt {new['call_id']}")
        before = Counter(_projection_lines(accepted["packet"]))
        after = Counter(_projection_lines(packet))
        removed, added = before - after, after - before
        if removed:
            events.append("Superseded projection entries (remove from current index; "
                          "omission alone does not resolve a failure or invalidate evidence):")
            events.extend(line for line, count in removed.items() for _ in range(count))
        if added:
            events.append("Added/current projection entries:")
            events.extend(line for line, count in added.items() for _ in range(count))
        content = ("[RECORDED TOOL EVIDENCE delta - update the observation index, not the task]\n"
                   + "\n".join(events)) if events else ""
        # Large replacements are clearer as a new checkpoint, but lifecycle events
        # remain explicit and are never silently dropped by a size cap.
        if len(content) > len(packet) and packet:
            lifecycle = [event for event in events if event.startswith((
                "- invalidated read ", "- resolved failure "))]
            content = "[Evidence projection superseded in full; use this current index]\n"
            content += "\n".join(lifecycle) + ("\n" if lifecycle else "") + packet
    turn_scratch(state)["_pending_evidence_snapshot"] = {"snapshot": current, "content": content}
    return content


def accept_evidence_update(state: dict[str, Any], items: list[dict[str, Any]]) -> None:
    pending = turn_scratch(state).get("_pending_evidence_snapshot")
    if not isinstance(pending, dict):
        return
    content = pending["content"]
    if content and not any(item.get("role") == "developer" and item.get("content") == content
                           for item in items):
        return
    state["_accepted_evidence_snapshot"] = pending["snapshot"]
    turn_scratch(state).pop("_pending_evidence_snapshot", None)
