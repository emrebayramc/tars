from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from tars.agentic.tools.tool_runtime import _progress_label
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")


_NON_STREAM_RECOVERY_RATE_LIMIT_BACKOFFS_S = (5.0, 15.0)

_ACTION_LEDGER_MIN_TOOL_CALLS = int(
    os.environ.get("TARS_ACTION_LEDGER_MIN_TOOL_CALLS") or "24"
)
_ACTION_LEDGER_MIN_REPLAY_CHARS = int(
    os.environ.get("TARS_ACTION_LEDGER_MIN_REPLAY_CHARS") or "100000"
)
_FUNCTION_REPLAY_INLINE_BYTES_BUDGET = int(
    os.environ.get("TARS_FUNCTION_REPLAY_INLINE_BYTES") or str(1_000_000)
)
_CONTEXT_PRESSURE_REPLAY_BYTES_BUDGET = int(
    os.environ.get("TARS_CONTEXT_PRESSURE_REPLAY_BYTES") or str(80_000)
)
_STREAM_TIMEOUT_REPLAY_BUDGETS = (60_000, 30_000, 15_000)
_STREAM_FAILURE_FINAL_REPLAY_BUDGET = int(
    os.environ.get("TARS_STREAM_FAILURE_FINAL_REPLAY_BYTES") or "8_000"
)
_HOT_READ_KEEP_MAX_BYTES = int(
    os.environ.get("TARS_HOT_READ_KEEP_MAX_BYTES") or "20000"
)
_AUTO_PIN_READ_PATH_LIMIT = int(
    os.environ.get("TARS_AUTO_PIN_READ_PATH_LIMIT") or "24"
)
_AUTO_PIN_READ_BYTES_BUDGET = int(
    os.environ.get("TARS_AUTO_PIN_READ_BYTES") or "256000"
)
_EVIDENCE_NO_CHANGE_STREAK_REMINDER = int(
    os.environ.get("TARS_EVIDENCE_NO_CHANGE_STREAK_REMINDER") or "3"
)
_FILE_MUTATION_TOOL_NAMES = frozenset({"MultiFileBulkStrReplace", "Write", "Delete"})
_CONTEXT_REQUEST_ARG = "include_tool_results_next"
_PIN_TOOL_RESULTS_ARG = "pin_tool_results"
_UNPIN_TOOL_RESULTS_ARG = "unpin_tool_results"
_PIN_RESULT_ARG = "pin_result"
_EVIDENCE_ACTION_ARG = "evidence_action"
_EVIDENCE_REASON_ARG = "evidence_reason"
_EVIDENCE_ACTIONS = {
    "pin_current",
    "pin_prior",
    "unpin_prior",
    "request_prior_next",
    "no_change_needed",
}


def _find_unsafe_bash(batch: list[tuple[str, str, dict[str, Any]]]) -> int | None:
    for index, (_, name, args) in enumerate(batch):
        if name == "Shell" and args.get("approval_required") is True:
            return index
    return None


def _tool_action_summary(
    batch: list[tuple[str, str, dict[str, Any]]],
    results: list[dict[str, Any]],
    cwd: str | None = None,
) -> str:
    lines = []
    for (_, fn_name, fn_args), result_msg in zip(batch, results):
        label = _progress_label(fn_name, fn_args, cwd)
        output = result_msg.get("content", "")
        truncated = output[:800]
        if len(output) > 800:
            truncated += f"\n... ({len(output)} chars total)"
        lines.append(f"[{label}]\n{truncated}")
    return "\n\n".join(lines)


_CARRYOVER_MAX_CHARS = 1500


def _carryover_safe(value: Any) -> str:
    from tars.agentic.evidence.invocation_output import credential_redacted_output

    return credential_redacted_output(str(value or ""))


def _carryover_atom(value: Any) -> str:
    """Never turn a clipped/redacted identifier into a seemingly usable pointer."""
    text = str(value or "")
    if not text or _carryover_safe(text) != text or any(c in text for c in "\n\r\x00`"):
        return ""
    return text


def _carryover_args_key(entry: dict[str, Any]) -> tuple[str, str] | None:
    raw = entry.get("arguments_json")
    if not isinstance(raw, str) or not raw or _carryover_safe(raw) != raw:
        return None
    if "redacted" in raw.lower():
        return None
    def unique_object(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("duplicate argument keys")
        return dict(pairs)

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    try:
        args = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_constant)
        canonical = json.dumps(args, sort_keys=True, allow_nan=False)
    except (ValueError, RecursionError):
        return None
    if not isinstance(args, dict) or not args:
        return None
    return str(entry.get("name") or ""), canonical


def _carryover_diagnostics(output: str, depth: int = 0) -> str:
    """Unwrap receipt bodies, never arbitrary metadata (including command text)."""
    if depth > 8:
        return ""
    if output.startswith(("\x1eTARS_SHELL_RECEIPT\n", "(no stdout)\nstderr:\n")):
        from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts

        _, stdout, stderr = _shell_receipt_parts(output)
        return "\n".join(
            _carryover_diagnostics(part, depth + 1) for part in (stdout, stderr) if part
        )
    text = output.strip()
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        # External receipts have a human-readable prefix before their JSON envelope.
        _, separator, body = text.partition("\n")
        if separator and body.startswith("{"):
            nested = _carryover_diagnostics(body, depth + 1)
            if nested:
                return nested
        return text
    if isinstance(parsed, list):
        return "\n".join(_carryover_diagnostics(json.dumps(item), depth + 1) for item in parsed)
    if not isinstance(parsed, dict):
        return str(parsed or "")
    pieces = []
    # stderr last: retain the actual terminal diagnostic, not the wrapper/preamble.
    for field in (
        "message",
        "stdout",
        "stdout_excerpt",
        "output",
        "result",
        "results",
        "stderr",
        "stderr_excerpt",
    ):
        value = parsed.get(field)
        if isinstance(value, (str, dict, list)):
            pieces.append(
                _carryover_diagnostics(
                    value if isinstance(value, str) else json.dumps(value), depth + 1
                )
            )
    return "\n".join(pieces)


def _carryover_outcome(entry: dict[str, Any]) -> str:
    from tars.agentic.evidence.evidence_outcomes import is_failure_entry
    from tars.agentic.evidence.invocation_outcome import reported_failure

    output = str(entry.get("output") or "")
    try:
        envelope = json.loads(
            output.split("\n", 1)[-1] if output.startswith("External invocation") else output
        )
    except (ValueError, RecursionError):
        envelope = None
    if entry.get("name") == "ListInvocationEvidence" and isinstance(envelope, dict):
        if entry.get("execution_status") == "not_executed":
            return "NOT EXECUTED / no accepted completion"
        return (
            "UNRESOLVED FAILURE" if reported_failure(output, receipt_only=True)
            else "ACCEPTED receipt"
        )
    diagnostics = _carryover_diagnostics(output)
    receipt_failure = isinstance(envelope, dict) and (
        bool(envelope.get("reported_failure"))
        or envelope.get("status") == "timeout"
        or reported_failure(json.dumps(envelope))
    )
    shell_failure = False
    if entry.get("name") == "Shell":
        from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts

        _, stdout, stderr = _shell_receipt_parts(output)
        shell_failure = bool(reported_failure(stdout) or reported_failure(stderr))
    if is_failure_entry(entry) or reported_failure(diagnostics) or receipt_failure or shell_failure:
        return "UNRESOLVED FAILURE"
    nonterminal = False
    if isinstance(envelope, dict):
        status = envelope.get("exit_status")
        states = [envelope.get("status"), status.get("state") if isinstance(status, dict) else None]
        nonterminal = any(
            value
            in ("pending", "unknown", "running", "queued", "awaiting_approval", "not_executed")
            for value in states
        )
    if nonterminal or entry.get("execution_status") == "not_executed" or not output.strip():
        return "NOT EXECUTED / no accepted completion"
    return "ACCEPTED receipt"


def _carryover_excerpt(text: str, limit: int, *, tail: bool = False) -> str:
    """Clip only between whitespace-delimited tokens (IDs and paths stay whole)."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    words = text.split()
    chosen = []
    used = 1
    for word in reversed(words) if tail else words:
        if len(word) + used + 1 > limit:
            break
        chosen.append(word)
        used += len(word) + 1
    if tail:
        return (
            "… " + " ".join(reversed(chosen)) if chosen else "[oversized diagnostic token omitted]"
        )
    return " ".join(chosen) + " …" if chosen else "[oversized diagnostic token omitted]"


def _carryover_fact(entry: dict[str, Any], outcome: str) -> str:
    from tars.agentic.evidence.evidence_outcomes import entry_fact

    text = _carryover_safe(_carryover_diagnostics(str(entry.get("output") or "")))
    # A tool may echo its command. Commands are not carryover facts.
    try:
        args = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError, RecursionError):
        args = None
    if isinstance(args, dict) and isinstance(args.get("command"), str) and args["command"]:
        text = text.replace(_carryover_safe(args["command"]), "[command omitted]")
    safe_entry = {"name": entry.get("name"), "output": text}
    if outcome == "UNRESOLVED FAILURE":
        # Bound the tail, not the head of a long final traceback line.
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        lines = [line for line in lines if not re.fullmatch(r"\(exit code: -?\d+\)", line, re.I)]
        tail = "; ".join(lines[-2:])
        return _carryover_excerpt(tail, 240, tail=True) or "failed"
    fact = entry_fact(safe_entry)
    terminal_facts = [
        line
        for line in text.splitlines()
        if re.search(r"\b(?:passed|success|created|updated|deleted)\b", line, re.I)
    ]
    if terminal_facts:
        fact = terminal_facts[-1]
    # entry_fact's legacy bound can cut an identifier. Choose a whole-token
    # excerpt from the original diagnostic instead when it had to clip.
    if fact.endswith("…"):
        fact = next((line for line in text.splitlines() if line.strip()), "")
    return _carryover_excerpt(fact, 160)


def _compress_action_log(
    raw_log: str, assistant_text: str, state: dict[str, Any] | None = None
) -> str:
    """Pure terminal carryover: bounded receipts, never inferred completion."""
    state = state or {}
    chain = state.get("_turn_function_chain")
    chain = chain if isinstance(chain, list) else []
    inherited_ids = set(turn_scratch(state).get("_inherited_tool_call_ids") or [])
    current_ids = set()
    rounds = state.get("_turn_evidence_rounds") or []
    for round_ in rounds if isinstance(rounds, list) else []:
        if isinstance(round_, dict):
            for call in round_.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("call_id"):
                    current_ids.add(str(call["call_id"]))
    entries = [
        entry
        for entry in chain
        if isinstance(entry, dict)
        and entry.get("call_id")
        and not entry.get("inherited")
        and (str(entry["call_id"]) not in inherited_ids or str(entry["call_id"]) in current_ids)
    ]
    # Only actual, known-equivalent successes supersede a failure. Unknown or
    # redacted arguments retain per-call identity; pending calls resolve nothing.
    successes: set[tuple[str, str]] = set()
    failures = []
    accepted = []
    for entry in reversed(entries):
        outcome = _carryover_outcome(entry)
        key = _carryover_args_key(entry)
        if outcome == "UNRESOLVED FAILURE":
            if key is None or key not in successes:
                failures.append((entry, outcome))
        elif outcome == "ACCEPTED receipt":
            if key is not None:
                successes.add(key)
            accepted.append((entry, outcome))
        else:
            failures.append((entry, outcome))

    pending = []
    batch = state.get("_pending_batch")
    for call in batch if isinstance(batch, list) else []:
        if isinstance(call, (tuple, list)) and len(call) == 3:
            pending.append(
                ({"call_id": call[0], "name": call[1]}, "NOT EXECUTED (approval pending)")
            )
    approval = state.get("pending_tool")
    if isinstance(approval, dict):
        call_id = approval.get("id") or approval.get("call_id")
        if not any(entry.get("call_id") == call_id for entry, _ in pending):
            pending.append(
                (
                    {"call_id": call_id, "name": approval.get("name")},
                    "NOT EXECUTED (approval pending)",
                )
            )

    important = [
        pair for pair in accepted if pair[0].get("name") in _FILE_MUTATION_TOOL_NAMES | {"Shell"}
    ]
    other = [
        pair
        for pair in accepted
        if pair[0].get("name") not in _FILE_MUTATION_TOOL_NAMES | {"Shell"}
    ]
    pairs = failures + pending + important + other
    if not pairs:
        if not raw_log:
            return ""
        # Raw summaries have no authoritative call pairing. Only recognizable
        # diagnostic/fact lines survive; labels and arbitrary commands do not.
        safe = _carryover_safe(raw_log)
        lines = [
            line.strip()
            for line in safe.splitlines()
            if re.match(
                r"^(?:ERROR:|BLOCKED:|TIMEOUT:|Traceback|[\w.]*Error:|\d+ passed\b|FAILED\b)",
                line.strip(),
            )
        ]
        tail = "\n".join(lines)
        return (
            "Unverified raw diagnostics (no trustworthy current receipts):\n"
            + (
                _carryover_excerpt(tail, 1200, tail=True)
                if tail
                else "Raw output omitted; completion is unknown."
            )
            + "\nBounded excerpt; other raw text omitted."
        )

    lines = []
    omitted = 0
    omitted_pointers = 0
    # Reserve a footer even when all receipts fit: facts are bounded excerpts.
    reserve = 120 + len(str(len(pairs))) * 2
    budget = _CARRYOVER_MAX_CHARS - reserve
    pointers = []
    higher_priority_omitted = False
    for entry, outcome in pairs:
        call_id = _carryover_atom(entry.get("call_id"))
        name = _carryover_safe(entry.get("name") or "tool")
        name = name if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,47}", name) else "[tool name omitted]"
        fact = _carryover_fact(entry, outcome) if entry.get("output") else ""
        line = f"- {outcome}: {name} call_id={call_id or '[unavailable/redacted]'}"
        if fact:
            line += f"; {fact}"
        if (higher_priority_omitted and outcome == "ACCEPTED receipt") or sum(
            len(item) + 1 for item in lines
        ) + len(line) > budget:
            if outcome != "ACCEPTED receipt":
                higher_priority_omitted = True
            omitted += 1
            if entry.get("artifact_path"):
                omitted_pointers += 1
            continue
        lines.append(line)
        artifact = _carryover_atom(entry.get("artifact_path"))
        if entry.get("artifact_path"):
            if artifact and call_id:
                full = entry.get("full_output_chars")
                kind = (
                    "full archive"
                    if type(full) is int and full > 0
                    else "receipt artifact (not proven full)"
                )
                pointers.append(f"  {call_id} {kind}: `{artifact}`")
            else:
                omitted_pointers += 1
    # Diagnostics win over artifact metadata, which remains atomic and honest.
    for pointer in pointers:
        if sum(len(item) + 1 for item in lines) + len(pointer) <= budget:
            lines.append(pointer)
        else:
            omitted_pointers += 1
    lines.append(
        f"Bounded excerpts; omitted {omitted} receipt(s), "
        f"{omitted_pointers} artifact pointer(s); not exhaustive."
    )
    return "\n".join(lines)


def _evidence_no_change_reminder(state: dict[str, Any]) -> str:
    streak = int(turn_scratch(state).get("_evidence_no_change_streak") or 0)
    if streak < _EVIDENCE_NO_CHANGE_STREAK_REMINDER:
        return ""
    chain: list[dict[str, Any]] = state.get("_turn_function_chain") or []
    replay_chars = sum(
        len(str(entry.get("output") or "")) + len(str(entry.get("arguments_json") or ""))
        for entry in chain
        if entry.get("call_id")
    )
    if len(chain) < _ACTION_LEDGER_MIN_TOOL_CALLS and replay_chars < _ACTION_LEDGER_MIN_REPLAY_CHARS:
        return ""
    return (
        f"<system_reminder>\n"
        f"You left evidence context unchanged {streak} batches in a row while this turn has a large tool replay. "
        "Before more discovery, call ManageEvidence to pin central evidence, request prior "
        "evidence back inline, or unpin stale evidence.\n"
        "</system_reminder>"
    )
