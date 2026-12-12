"""Bounded, executor-independent reads of saved tool and invocation evidence."""
from __future__ import annotations

import json
from typing import Any

from tars.agentic.evidence.receipt_provenance import execution_provenance
from tars.agentic.evidence.tool_evidence_ref import EVIDENCE_REF_PREFIX, resolve_tool_evidence_refs, tool_evidence_ref
from tars.runtime_context import turn_scratch

LIST_INVOCATION_EVIDENCE_DEFINITION = {
    "type": "function",
    "function": {
        "name": "ListInvocationEvidence",
        "description": (
            "List saved tool results, newest first, optionally by turn_id; read a "
            "source_call_id or its exact short reference in bounded character ranges. Retrieves historical evidence "
            "without executing tools or verifying current state. It cannot recover "
            "exit metadata an executor never supplied; do not repeat an unchanged lookup."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 16},
                "source_call_id": {"type": "string", "minLength": 1},
                "turn_id": {"type": "integer", "minimum": 1},
                "start_char": {
                    "type": "integer", "minimum": 0,
                    "description": "Character offset within source_call_id; omit for a list.",
                },
                "max_chars": {
                    "type": "integer", "minimum": 1, "maximum": 16000,
                    "description": "Saved-output character budget: shared by list excerpts, "
                    "or one source_call_id range. Identifiers and metadata are separate.",
                },
            },
            "additionalProperties": False,
        },
    },
}


def _index(state: dict[str, Any] | None) -> dict[str, Any]:
    index = (state or {}).get("_external_invocation_evidence_by_source_call")
    return index if isinstance(index, dict) else {}


def _summary(source_call_id: str, evidence: dict[str, Any]) -> dict[str, str]:
    def compact(value: Any, limit: int) -> str:
        text = " ".join(str(value or "").split())
        return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."

    return {
        "source_call_id": source_call_id,
        "endpoint": compact(evidence.get("endpoint"), 280),
    }


def _saved_tool_entries(state: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    entries = {}
    by_turn = (state or {}).get("_tool_evidence_by_turn") or {}
    for turn_id, chain in sorted(by_turn.items(), key=lambda pair: int(pair[0])):
        if not isinstance(chain, list):
            continue
        for entry in chain:
            if isinstance(entry, dict) and entry.get("call_id"):
                entries[str(entry["call_id"])] = {
                    **entry,
                    "turn_id": entry.get("turn_id", entry.get("inherited_from_turn_id", int(turn_id))),
                }
    for entry in (state or {}).get("_turn_function_chain") or []:
        if isinstance(entry, dict) and entry.get("call_id"):
            previous = entries.get(str(entry["call_id"])) or {}
            entries[str(entry["call_id"])] = {
                **previous, **entry,
                "turn_id": entry.get(
                    "turn_id", entry.get(
                        "inherited_from_turn_id",
                        previous.get("turn_id", (state or {}).get("_current_turn_id")),
                    ),
                ),
            }
    return entries


def _saved_summary(call_id: str, entry: dict[str, Any], max_chars: int) -> dict[str, Any]:
    from tars.agentic.evidence.invocation_output import credential_redacted_output

    output = credential_redacted_output(str(entry.get("output") or ""))
    return {
        "source_call_id": call_id,
        "turn_id": entry.get("turn_id"),
        "tool": entry.get("name"),
        "label": credential_redacted_output(str(entry.get("label") or ""))[:240],
        "output_excerpt": output[:min(200, max_chars)],
        "inline_output_chars": len(output),
        "reported_full_output_chars": entry.get("full_output_chars"),
    }


def _read_saved_result(
    call_id: str, entry: dict[str, Any], *, start: int, max_chars: int, state=None,
    lookup_call_id: str | None = None,
) -> str:
    from tars.agentic.context.replay_evidence import _entry_output_for_replay
    from tars.agentic.evidence.invocation_output import credential_redacted_output

    output = credential_redacted_output(_entry_output_for_replay(
        entry, hydrate_full_artifact=True,
    ))
    arguments = credential_redacted_output(str(entry.get("arguments_json") or "{}"))
    end = min(start + max_chars, len(output))
    result = json.dumps({
        "ok": True,
        "source_call_id": call_id, "source_turn_id": entry.get("turn_id"),
        "tool": entry.get("name"), "recorded_at": entry.get("recorded_at"),
        "execution_status": entry.get("execution_status"),
        **execution_provenance(state, call_id),
        "arguments_excerpt": arguments[:1000], "arguments_chars": len(arguments),
        "output": output[start:end],
        "available_output_chars": len(output),
        "reported_full_output_chars": entry.get("full_output_chars"),
        "start_char": start, "next_char_offset": end if end < len(output) else None,
        "interpretation": (
            "Recorded evidence only; not a new execution or current-state verification. "
            "When execution_receipt_recovery.lookup_can_recover is false, another "
            "lookup cannot confirm execution. Reconcile the original executor operation; "
            "do not rerun its side effects."
        ),
    }, ensure_ascii=False)
    if state is not None and lookup_call_id:
        turn_scratch(state).setdefault("_invocation_lookup_sources", {})[lookup_call_id] = call_id
    return result


def invocation_digest(state: dict[str, Any], prior_tool_evidence: list[dict]) -> tuple[list, int]:
    """Project only explicitly linked and recent observed calls, without deleting the index."""
    index = _index(state)
    transition = state.get("_conversation_transition")
    refs = transition.get("supporting_evidence_refs") if isinstance(transition, dict) else []
    selected = {
        ref for ref in refs or [] if isinstance(ref, str)
    } if isinstance(refs, list) else set()
    selected.update(
        entry["call_id"] for entry in prior_tool_evidence
        if isinstance(entry, dict) and isinstance(entry.get("call_id"), str)
    )
    valid = [(key, value) for key, value in index.items()
             if isinstance(key, str) and isinstance(value, dict)]
    digest = [_summary(key, value) for key, value in valid if key in selected]
    return digest, len(valid) - len(digest)


def _request_error(message: str, code: str = "invalid_arguments") -> str:
    return json.dumps({"ok": False, "status": "error", "error_code": code, "error": message})


def list_invocation_evidence(
    state: dict[str, Any] | None, args: dict[str, Any], *, lookup_call_id: str | None = None,
) -> str:
    if not isinstance(args, dict) or set(args) - {
        "offset", "limit", "source_call_id", "turn_id", "start_char", "max_chars",
    }:
        return _request_error(
            "Use offset, limit, turn_id and max_chars to list; "
            "use source_call_id, start_char and max_chars to read a saved result.",
        )
    offset, limit, call_id = args.get("offset", 0), args.get("limit", 8), args.get("source_call_id")
    turn_id, start, max_chars = args.get("turn_id"), args.get("start_char", 0), args.get("max_chars", 8000)
    if (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 16
            or (call_id is not None and (not isinstance(call_id, str) or not call_id))
            or (turn_id is not None and (type(turn_id) is not int or turn_id < 1))
            or type(start) is not int or start < 0
            or type(max_chars) is not int or not 1 <= max_chars <= 16000):
        return _request_error(
            "offset/start_char must be nonnegative integers, limit 1-16, max_chars 1-16000; "
            "source_call_id must be a nonempty string and turn_id a positive integer.",
        )
    if call_id is None and start:
        return _request_error("start_char requires source_call_id; use offset to page list items.")
    index = _index(state)
    saved = _saved_tool_entries(state)
    if call_id is not None:
        if call_id.startswith(EVIDENCE_REF_PREFIX):
            match = resolve_tool_evidence_refs(state or {}, {call_id}).get(call_id)
            if match is None:
                return _request_error(
                    "Unknown or ambiguous reference; list the source turn for exact IDs.", "not_found"
                )
            call_id = match
        entry = saved.get(call_id)
        if entry is not None and (
            turn_id is None or str(entry.get("turn_id")) == str(turn_id)
        ):
            return _read_saved_result(
                call_id, entry, start=start, max_chars=max_chars,
                state=state, lookup_call_id=lookup_call_id,
            )
        evidence = index.get(call_id)
        if not isinstance(evidence, dict) or turn_id is not None:
            return _request_error(
                "No exact match. List the source turn and copy its reference instead of guessing.", "not_found"
            )
        from tars.agentic.evidence.invocation_evidence import redacted_invocation_output

        return _read_saved_result(call_id, {
            "name": evidence.get("tool"), "output": redacted_invocation_output(evidence),
        }, start=start, max_chars=max_chars, state=state, lookup_call_id=lookup_call_id)
    entries = [
        (key, value, True) for key, value in reversed(list(saved.items()))
        if turn_id is None or str(value.get("turn_id")) == str(turn_id)
    ]
    if turn_id is None:
        entries.extend(
            (key, value, False) for key, value in reversed(list(index.items()))
            if key not in saved and isinstance(key, str) and isinstance(value, dict)
        )
    page = entries[offset:offset + limit]
    next_offset = offset + len(page)
    items = []
    remaining = max_chars
    for key, value, recorded_tool in page:
        item = _saved_summary(key, value, remaining) if recorded_tool else _summary(key, value)
        item["source_ref"] = tool_evidence_ref(key)
        item.update(execution_provenance(state, key))
        remaining -= len(item.get("output_excerpt", ""))
        items.append(item)
    return json.dumps({
        "ok": True,
        "total": len(entries),
        "items": items,
        "next_offset": next_offset if next_offset < len(entries) else None,
        "interpretation": "Excerpts share max_chars; metadata is separate. "
        "Use source_call_id to read omitted output. Recorded outputs are not verified conclusions.",
    }, ensure_ascii=False)
