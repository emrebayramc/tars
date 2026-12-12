"""Short, exact references to server-recorded tool calls."""
from hashlib import sha256
from itertools import chain

EVIDENCE_REF_PREFIX = "ev:"
_HEX = "0123456789abcdef"


def _check_digit(digits: str) -> str:
    return _HEX[sum(int(digit, 16) for digit in digits) % 16]


def tool_evidence_ref(call_id: str) -> str:
    digits = sha256(call_id.encode()).hexdigest()[:10]
    return EVIDENCE_REF_PREFIX + digits + _check_digit(digits)


def _valid_ref(ref: str) -> bool:
    digits = ref.removeprefix(EVIDENCE_REF_PREFIX)
    return (
        ref.startswith(EVIDENCE_REF_PREFIX) and len(digits) == 11 and all(digit in _HEX for digit in digits)
        and digits[-1] == _check_digit(digits[:-1])
    )


def resolve_tool_evidence_refs(state, refs: set[str]) -> dict[str, str]:
    requested = {ref for ref in refs if _valid_ref(ref)}
    if not requested:
        return {}
    recorded = (state.get("_tool_evidence_by_turn") or {}).values()
    entries = chain.from_iterable([
        *(entries for entries in recorded if isinstance(entries, list)),
        state.get("_turn_function_chain") or [],
    ])
    call_ids = {
        entry["call_id"] for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("call_id"), str)
    }
    call_ids.update(
        key for key in (state.get("_external_invocation_evidence_by_source_call") or {})
        if isinstance(key, str)
    )
    matches: dict[str, str] = {}
    ambiguous = set()
    for call_id in call_ids:
        ref = tool_evidence_ref(call_id)
        if ref not in requested:
            continue
        if ref in matches:
            ambiguous.add(ref)
        else:
            matches[ref] = call_id
    return {ref: call_id for ref, call_id in matches.items() if ref not in ambiguous}
