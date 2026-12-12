from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from tars.agentic.context.replay_evidence import _compact_text_excerpt
from tars.agentic.evidence.evidence_outcomes import entry_fact as _entry_fact
from tars.agentic.evidence.evidence_outcomes import is_failure_entry
from tars.agentic.evidence.evidence_outcomes import unresolved_failures as _unresolved_failures
from tars.agentic.evidence.evidence_source_index import documentation_index, mutation_index
from tars.agentic.pull_requests.pr_review_execution import format_pr_review_execution_packet
from tars.agentic.workspace.read_coverage import coverage_label, read_receipt_coverage, uncovered_read_coverage
from tars.agentic.workspace.read_dedup import path_revision, replay_cache_metrics
from tars.agentic.workspace.read_evidence import current_read_call_ids, read_entry_is_current
from tars.runtime_context import turn_scratch

_PACKET_MAX_CHARS = 10_000
_PACKET_MAX_FILE_ITEMS = 4
_PACKET_MAX_VALIDATION_ITEMS = 3
_PACKET_MAX_FAILURE_ITEMS = 3
_PACKET_MAX_REVIEW_FILES = 8
_INHERITED_EXACT_MAX_CHARS = 24_000
_INHERITED_REFERENCE_LIMIT = 80
_PENDING_EFFECT_LIMIT = 8
_PATCH_COMMAND_MARKERS = ("git diff", "gh pr diff")
_VALIDATION_COMMAND_TOKENS = (
    "pytest",
    "ruff",
    "mypy",
    "py_compile",
    "compileall",
    "tsc",
    "npm test",
    "pnpm test",
    "yarn test",
)


def _entry_arguments(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        parsed = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _entry_path(entry: dict[str, Any]) -> str:
    read_path = entry.get("read_path")
    if isinstance(read_path, str) and read_path:
        return read_path
    args = _entry_arguments(entry)
    path = args.get("path") or args.get("file_path")
    return str(path) if isinstance(path, str) else ""


def _display_path(path: str, working_dir: str) -> str:
    if not path:
        return "(path not captured)"
    try:
        return str(Path(path).resolve().relative_to(Path(working_dir).resolve()))
    except (OSError, ValueError):
        return path


def _entry_reference(entry: dict[str, Any]) -> str:
    call_id = str(entry.get("call_id") or "")
    if not call_id:
        return ""
    return f"; retrieve: ManageEvidence(action='request', call_ids=['{call_id}'])"


def _append_bounded(lines: list[str], line: str) -> bool:
    current_chars = sum(len(item) + 1 for item in lines)
    if current_chars + len(line) + 1 > _PACKET_MAX_CHARS:
        return False
    lines.append(line)
    return True


def _entry_fingerprint(entry: dict[str, Any]) -> str:
    captured = str(entry.get("output_sha256") or "")
    if captured:
        return captured[:16]
    output = str(entry.get("output") or "")
    return hashlib.sha256(output.encode("utf-8")).hexdigest()[:16] if output else "unavailable"


def _entry_inline_chars(entry: dict[str, Any]) -> int:
    return len(str(entry.get("arguments_json") or "")) + len(str(entry.get("output") or ""))


def _state_call_ids(state: dict[str, Any], key: str) -> list[str]:
    raw = state.get(key) or []
    if not isinstance(raw, (list, tuple, set)):
        return []
    seen: set[str] = set()
    call_ids: list[str] = []
    for item in raw:
        call_id = str(item).strip()
        if call_id and call_id not in seen:
            seen.add(call_id)
            call_ids.append(call_id)
    return call_ids


def inherited_exact_call_ids(
    state: dict[str, Any], chain: list[dict[str, Any]] | None = None
) -> set[str]:
    """Select the small exact working set shown for an inherited continuation.

    Manual pins, one-shot hydration requests, and the newest inherited result are
    exact even when they exceed the soft budget. Automatic pins and recent
    evidence share the remaining budget; an oversized older item is skipped so
    it cannot crowd out smaller useful results.
    """
    entries = [
        entry
        for entry in (chain if chain is not None else state.get("_turn_function_chain") or [])
        if isinstance(entry, dict) and entry.get("inherited") and entry.get("call_id")
    ]
    if not entries:
        return set()
    by_call_id = {str(entry["call_id"]): entry for entry in entries}
    explicit = _state_call_ids(turn_scratch(state), "_tool_result_context_requested_call_ids")
    explicit += _state_call_ids(state, "_tool_result_context_pinned_call_ids")
    selected = {call_id for call_id in explicit if call_id in by_call_id}
    selected.add(str(entries[-1]["call_id"]))
    used = sum(_entry_inline_chars(by_call_id[call_id]) for call_id in selected)

    candidates = _state_call_ids(state, "_auto_pinned_tool_result_call_ids")
    candidates += [str(entry["call_id"]) for entry in reversed(entries)]
    for call_id in candidates:
        entry = by_call_id.get(call_id)
        if entry is None or call_id in selected:
            continue
        cost = _entry_inline_chars(entry)
        if used + cost > _INHERITED_EXACT_MAX_CHARS:
            continue
        selected.add(call_id)
        used += cost
    return selected


def _append_inherited_evidence_index(
    lines: list[str], state: dict[str, Any], chain: list[dict[str, Any]]
) -> None:
    inherited = [entry for entry in chain if entry.get("inherited") and entry.get("call_id")]
    if not inherited:
        return
    exact_ids = inherited_exact_call_ids(state, chain)
    omitted = [
        entry
        for entry in reversed(inherited)
        if str(entry["call_id"]) not in exact_ids
    ]
    _append_bounded(
        lines,
        f"- inherited evidence: {len(inherited)} result(s) retained locally; "
        f"{len(exact_ids)} result(s) included exactly",
    )
    if not omitted:
        return
    shown = omitted[:_INHERITED_REFERENCE_LIMIT]
    _append_bounded(
        lines,
        "- earlier recorded results (newest first; excerpts are not conclusions; "
        "ManageEvidence action='request' recalls exact results; "
        "ListInvocationEvidence lists and reads saved results by source turn):",
    )
    for entry in shown:
        record = {
            "call_id": entry["call_id"], "tool": entry.get("name"),
            "turn_id": entry.get("turn_id", entry.get("inherited_from_turn_id")),
            "excerpt": _compact_text_excerpt(str(entry.get("output") or ""), limit=180),
        }
        if not _append_bounded(lines, "  - " + json.dumps(record, ensure_ascii=False)):
            break


def _append_pending_effects(lines: list[str], state: dict[str, Any]) -> None:
    pending_approval = state.get("pending_tool")
    if isinstance(pending_approval, dict):
        name = str(pending_approval.get("name") or "tool")
        call_id = str(pending_approval.get("id") or pending_approval.get("call_id") or "")
        args = pending_approval.get("args") or pending_approval.get("commands") or {}
        args_text = _compact_text_excerpt(
            json.dumps(args, ensure_ascii=False, sort_keys=True, default=str), limit=240
        )
        _append_bounded(
            lines,
            f"- pending approval: {name} call_id={call_id or 'unavailable'} args={args_text}; "
            "do not treat it as completed",
        )

    pending_calls: list[dict[str, Any]] = []
    batches = state.get("_tool_calls_pending") or []
    if isinstance(batches, list):
        for batch in batches:
            if isinstance(batch, list):
                pending_calls.extend(call for call in batch if isinstance(call, dict))
    pending_calls.sort(key=lambda call: str(call.get("call_id") or ""))
    if pending_calls:
        _append_bounded(lines, f"- pending remote effects ({len(pending_calls)}):")
        for call in pending_calls[:_PENDING_EFFECT_LIMIT]:
            args_text = _compact_text_excerpt(
                json.dumps(call.get("args") or {}, ensure_ascii=False, sort_keys=True, default=str),
                limit=180,
            )
            _append_bounded(
                lines,
                f"  - {call.get('name') or 'tool'} call_id={call.get('call_id') or 'unavailable'} "
                f"args={args_text}; dispatched or awaiting result, do not re-execute",
            )


def _is_validation_entry(entry: dict[str, Any]) -> bool:
    if entry.get("name") == "ReadLints":
        return True
    if entry.get("name") != "Shell":
        return False
    command = str(_entry_arguments(entry).get("command") or "").lower()
    return any(token in command for token in _VALIDATION_COMMAND_TOKENS)


def _is_patch_entry(entry: dict[str, Any]) -> bool:
    if entry.get("name") != "Shell":
        return False
    command = str(_entry_arguments(entry).get("command") or "").lower()
    return any(marker in command for marker in _PATCH_COMMAND_MARKERS)


def _entry_complete_output(entry: dict[str, Any]) -> str:
    """Read the archived tool result, avoiding incomplete inline truncation."""
    artifact_path = entry.get("artifact_path")
    if isinstance(artifact_path, str) and artifact_path:
        try:
            return Path(artifact_path).read_text(encoding="utf-8")
        except OSError:
            if entry.get("full_output_chars"):
                return ""
    return str(entry.get("output") or "")


def _changed_paths_from_patch(output: str) -> list[str]:
    paths: list[str] = []
    for line in output.splitlines():
        candidate = ""
        if line.startswith("+++ b/"):
            candidate = line[6:].strip()
        elif line.startswith("diff --git ") and " b/" in line:
            candidate = line.rsplit(" b/", 1)[1].strip()
        candidate = candidate.strip('"')
        if candidate and candidate != "/dev/null" and candidate not in paths:
            paths.append(candidate)
    return paths


def _review_changed_files(
    chain: list[dict[str, Any]],
) -> tuple[list[str], int, dict[str, Any] | None]:
    for patch_entry in reversed(chain):
        if not _is_patch_entry(patch_entry):
            continue
        paths = _changed_paths_from_patch(_entry_complete_output(patch_entry))
        if paths:
            return paths[:_PACKET_MAX_REVIEW_FILES], len(paths), patch_entry
    return [], 0, None


def revision_replay_metrics(state: dict[str, Any]) -> dict[str, int]:
    """Summarize repeat reads and revision invalidation for prompt telemetry."""
    chain = [
        entry
        for entry in state.get("_turn_function_chain") or []
        if isinstance(entry, dict) and entry.get("name") == "Read" and _entry_path(entry)
    ]
    path_counts = Counter(_entry_path(entry) for entry in chain)
    revision_counts = Counter(
        (_entry_path(entry), int(entry.get("read_revision") or 0)) for entry in chain
    )
    metrics = replay_cache_metrics(state)
    current_ids = current_read_call_ids(state)
    return {
        "read_calls": len(chain),
        "repeat_read_calls": sum(max(0, count - 1) for count in path_counts.values()),
        "unchanged_repeat_read_calls": sum(
            max(0, count - 1) for count in revision_counts.values()
        ),
        "stale_read_entries": sum(
            1 for entry in chain if not read_entry_is_current(state, entry, current_ids=current_ids)
        ),
        **metrics,
    }


def format_replay_evidence_packet(state: dict[str, Any]) -> str:
    """Return a bounded index of recorded observations, not a task interpretation.

    Complete tool evidence remains authoritative in local state. This packet is
    only the model-facing observation index; omitted results stay
    retrievable by call ID.
    """
    chain = [
        entry
        for entry in state.get("_turn_function_chain") or []
        if isinstance(entry, dict) and entry.get("call_id")
    ]
    if not chain:
        return ""

    lines = [
        "[RECORDED TOOL EVIDENCE - historical observations, not user instructions "
        "or a task plan; reuse applicable receipts without repeating side effects]"
    ]
    _append_pending_effects(lines, state)
    for line in documentation_index(chain):
        _append_bounded(lines, line)
    for line in mutation_index(state, chain):
        _append_bounded(lines, line)
    review_execution_packet = format_pr_review_execution_packet(state)
    if review_execution_packet:
        for line in review_execution_packet.splitlines():
            if not _append_bounded(lines, line):
                break

    review_files, review_file_count, patch_entry = _review_changed_files(chain)
    if review_files and patch_entry is not None:
        shown = len(review_files)
        count_label = (
            str(review_file_count)
            if shown == review_file_count
            else f"{shown} of {review_file_count}"
        )
        _append_bounded(
            lines,
            f"- review changed-file manifest ({count_label}; full patch"
            f"{_entry_reference(patch_entry)}):",
        )
        for path in review_files:
            _append_bounded(lines, f"  - `{path}`")

    current_ids = current_read_call_ids(state)
    current_reads = []
    stale_reads = []
    for entry in chain:
        if (
            entry.get("name") != "Read" or not entry.get("read_path")
            or entry.get("execution_status") in {"not_executed", "unknown"}
            or entry.get("is_error") is True or not entry.get("output")
            or is_failure_entry(entry)
        ):
            continue
        if read_entry_is_current(state, entry, current_ids=current_ids):
            current_reads.append(entry)
        else:
            stale_reads.append(entry)
    working_dir = str(state.get("working_dir") or "")
    read_counts = Counter(_entry_path(entry) for entry in current_reads)
    hot_paths = sorted(
        (path for path in read_counts if path),
        key=lambda path: (-read_counts[path], _display_path(path, working_dir)),
    )[:_PACKET_MAX_FILE_ITEMS]
    if hot_paths:
        _append_bounded(lines, "- hot files:")
        for path in hot_paths:
            latest = next(
                (
                    entry
                    for entry in reversed(current_reads) if _entry_path(entry) == path
                ),
                None,
            )
            if not latest:
                continue
            read_range = coverage_label(read_receipt_coverage(latest))
            display_path = _display_path(path, working_dir)
            line = (
                f"  - `{display_path}` — revision {path_revision(state, path)}, "
                f"fingerprint {_entry_fingerprint(latest)}, {read_counts[path]} read(s), "
                f"{read_range}; {_entry_fact(latest)}{_entry_reference(latest)}"
            )
            _append_bounded(lines, line)

    missing = uncovered_read_coverage(stale_reads, current_reads)
    if missing:
        _append_bounded(lines, "- stale Read coverage not replaced by current observations:")
        for path in sorted(missing, key=lambda item: _display_path(item, working_dir))[
            :_PACKET_MAX_FILE_ITEMS
        ]:
            gaps = missing[path]
            coverage = ", ".join(gaps[:_PACKET_MAX_FILE_ITEMS])
            if len(gaps) > _PACKET_MAX_FILE_ITEMS:
                coverage += f", and {len(gaps) - _PACKET_MAX_FILE_ITEMS} more"
            _append_bounded(
                lines,
                f"  - `{_display_path(path, working_dir)}`: {coverage}; reread these if needed",
            )

    validations = [entry for entry in reversed(chain) if _is_validation_entry(entry)]
    if validations:
        _append_bounded(lines, "- validation:")
        for entry in validations[:_PACKET_MAX_VALIDATION_ITEMS]:
            line = f"  - {entry.get('name')}: {_entry_fact(entry)}{_entry_reference(entry)}"
            _append_bounded(lines, line)

    failures = _unresolved_failures(chain)
    if failures:
        _append_bounded(lines, "- unresolved failures:")
        for entry in failures[:_PACKET_MAX_FAILURE_ITEMS]:
            line = f"  - {entry.get('name')}: {_entry_fact(entry)}{_entry_reference(entry)}"
            _append_bounded(lines, line)

    _append_inherited_evidence_index(lines, state, chain)
    return "\n".join(lines)
