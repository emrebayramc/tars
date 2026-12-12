"""Receipt-aware outcomes for the model-facing execution evidence index."""

from __future__ import annotations

import json
import re
from typing import Any

from tars.agentic.context.replay_compaction import compact_text_excerpt, extract_output_facts
from tars.agentic.evidence.invocation_evidence import _shell_receipt_parts
from tars.agentic.evidence.invocation_outcome import reported_failure

_LEGACY_EXIT = re.compile(r"\(exit code: (-?\d+)\)\s*$", re.IGNORECASE)


def is_failure_entry(entry: dict[str, Any]) -> bool:
    output = str(entry.get("output") or "")
    if reported_failure(
        output, receipt_only=entry.get("name") == "ListInvocationEvidence",
    ) or output.lstrip().startswith("DUPLICATE TOOL CALL:"):
        return True
    if entry.get("name") != "Shell":
        return False
    receipt, _, _ = _shell_receipt_parts(output)
    legacy = _LEGACY_EXIT.search(output)
    return (
        entry.get("exit_code", 0) != 0
        or receipt.get("state") == "timed_out"
        or receipt.get("code", 0) not in (0, None)
        or bool(legacy and int(legacy.group(1)) != 0)
    )


def entry_fact(entry: dict[str, Any]) -> str:
    output = str(entry.get("output") or "")
    if is_failure_entry(entry):
        # Tracebacks often start with unrelated dependency warnings. Keep the
        # actual terminal diagnostic rather than promoting the first warning.
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        diagnostics = [line for line in lines if not _LEGACY_EXIT.fullmatch(line)]
        return compact_text_excerpt("; ".join(diagnostics[-2:]), limit=240) or "failed"
    facts = extract_output_facts(output, limit=1)
    return facts[0] if facts else "no concise result fact"


def _retry_key(entry: dict[str, Any]) -> tuple[str, str]:
    try:
        arguments = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        arguments = {}
    return str(entry.get("name") or ""), json.dumps(arguments, sort_keys=True)


def unresolved_failures(chain: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one latest failure per equivalent call until a real success resolves it."""
    seen: set[tuple[str, str]] = set()
    failures = []
    for entry in reversed(chain):
        key = _retry_key(entry)
        if key in seen:
            continue
        seen.add(key)
        if is_failure_entry(entry):
            failures.append(entry)
    return failures
