from __future__ import annotations

import json
import logging
import os
from typing import Any

from tars.agentic.evidence.action_log import (
    _AUTO_PIN_READ_BYTES_BUDGET,
    _AUTO_PIN_READ_PATH_LIMIT,
    _CONTEXT_REQUEST_ARG,
    _EVIDENCE_ACTION_ARG,
    _EVIDENCE_ACTIONS,
    _EVIDENCE_REASON_ARG,
    _PIN_RESULT_ARG,
    _PIN_TOOL_RESULTS_ARG,
    _UNPIN_TOOL_RESULTS_ARG,
)
from tars.agentic.evidence.tool_evidence_replay_selection import select_replay_kept_call_ids
from tars.agentic.tools.tool_dedup import (
    _DEDUP_HARD_LIMITS,
    _normalize_dedup_args,
)
from tars.agentic.workspace.read_file_helpers import (
    entry_has_successful_output as _entry_has_successful_output,
)
from tars.agentic.workspace.read_file_helpers import (
    latest_mutation_indexes_by_path as _latest_mutation_indexes_by_path,
)
from tars.agentic.workspace.read_file_helpers import (
    path_signature_from_chain_entry as _path_signature_from_chain_entry,
)
from tars.agentic.workspace.read_file_helpers import (
    read_signature_from_args as _read_signature_from_args,
)
from tars.agentic.workspace.read_file_helpers import (
    read_signature_from_chain_entry as _read_signature_from_chain_entry,
)
from tars.agentic.workspace.tool_file_ops import _invalidate_read_cache
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")

_MANAGE_EVIDENCE_RESULTS_KEY = "_manage_evidence_results"
_MANAGE_EVIDENCE_APPLIED_VERB = {
    "pin": "pinned inline",
    "unpin": "unpinned",
    "request": "requested for the next step",
}
_MANAGE_EVIDENCE_REJECTED_REASON = {
    "pin": "call ids outside this turn",
    "unpin": "call ids that were not pinned by ManageEvidence",
    "request": "call ids outside this turn",
}


def _manage_evidence_message(action: str, applied: list[str], rejected: list[str]) -> str:
    if action not in _MANAGE_EVIDENCE_APPLIED_VERB:
        return (
            f"ERROR: unsupported ManageEvidence action {action!r}; expected one of "
            f"{', '.join(sorted(_MANAGE_EVIDENCE_APPLIED_VERB))}."
        )
    reason = _MANAGE_EVIDENCE_REJECTED_REASON[action]
    skipped = f" Skipped {reason}: {', '.join(rejected)}." if rejected else ""
    if any(call_id.startswith("tool-tree:") for call_id in rejected):
        skipped += " Objective change IDs are not retrievable tool evidence."
    if not applied:
        return f"ERROR: ManageEvidence '{action}' changed nothing.{skipped}"
    verb = _MANAGE_EVIDENCE_APPLIED_VERB[action]
    scope = (
        " Context retrieval only; the original result keeps its turn and revision, "
        "and this request is not verification evidence."
        if action == "request" else ""
    )
    return f"Evidence {verb}: {', '.join(applied)}.{scope}{skipped}"


def _record_manage_evidence_result(
    state: dict[str, Any],
    call_id: str,
    action: str,
    applied: list[str],
    rejected: list[str],
) -> None:
    if not call_id:
        return
    state.setdefault(_MANAGE_EVIDENCE_RESULTS_KEY, {})[str(call_id)] = (
        _manage_evidence_message(action, applied, rejected)
    )


def _manage_evidence_result(state: dict[str, Any] | None, call_id: str | None) -> str:
    """Return the outcome recorded when the batch's evidence decision was applied."""
    results = (state or {}).get(_MANAGE_EVIDENCE_RESULTS_KEY) or {}
    message = results.get(str(call_id or ""))
    if message:
        return str(message)
    return "ERROR: ManageEvidence was not applied; evidence context is unchanged."


def _tool_results_as_function_outputs(
    batch: list[tuple[str, str, dict[str, Any]]],
    tool_results: list[dict[str, Any]],
    state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    from tars.agentic.tools.tool_image_input import function_output
    from tars.agentic.workspace.read_evidence import current_read_call_ids, stale_read_output

    state = state if state is not None else {}
    read_ids = {call_id for call_id, name, _ in batch if name == "Read"}
    stale_reads = {}
    if read_ids:
        current_ids = current_read_call_ids(state)
        for entry in reversed(state.get("_turn_function_chain") or []):
            call_id = entry.get("call_id")
            if call_id not in read_ids or entry.get("name") != "Read":
                continue
            stale = stale_read_output(state, entry, current_ids=current_ids)
            if stale is not None:
                stale_reads[call_id] = stale
            read_ids.remove(call_id)
            if not read_ids:
                break

    results_by_id = {result["tool_call_id"]: result for result in tool_results}
    items: list[dict[str, Any]] = []
    for tc_id, fn_name, _fn_args in batch:
        result = results_by_id.get(tc_id)
        if not tc_id or result is None:
            continue
        items.append(
            {
                "type": "function_call_output",
                "call_id": tc_id,
                "output": function_output(
                    tc_id, stale_reads.get(tc_id, str(result.get("content") or "")), state, tool_name=fn_name,
                ),
                "status": "completed",
            }
        )
    return items


def _requested_tool_result_call_ids(state: dict[str, Any]) -> list[str]:
    raw = turn_scratch(state).get("_tool_result_context_requested_call_ids") or []
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _dedup_call_id_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _manual_pinned_tool_result_call_ids(state: dict[str, Any]) -> list[str]:
    return _dedup_call_id_list(state.get("_tool_result_context_pinned_call_ids") or [])


def _auto_pinned_tool_result_call_ids(state: dict[str, Any]) -> list[str]:
    return _dedup_call_id_list(state.get("_auto_pinned_tool_result_call_ids") or [])


def _extract_tool_result_context_requests(
    state: dict[str, Any],
    batch: list[tuple[str, str, dict[str, Any]]],
) -> dict[str, Any]:
    valid = {
        str(entry.get("call_id"))
        for entry in (state.get("_turn_function_chain") or [])
        if entry.get("call_id")
    }
    valid.update(str(tc_id) for tc_id, _fn_name, _fn_args in batch if tc_id)
    requested: list[str] = []
    seen: set[str] = set()
    pinned = _manual_pinned_tool_result_call_ids(state)
    pinned_seen = set(pinned)
    to_unpin: set[str] = set()
    to_pin: list[str] = []
    explicit_no_change = False
    evidence_actions: list[str] = []
    evidence_errors: list[str] = []
    for tc_id, fn_name, fn_args in batch:
        if fn_name == "ManageEvidence":
            manage_action = str(fn_args.pop("action", "") or "").strip()
            raw_call_ids = fn_args.pop("call_ids", [])
            call_ids = _dedup_call_id_list(
                raw_call_ids if isinstance(raw_call_ids, list) else [raw_call_ids]
            )
            resolvable = pinned_seen if manage_action == "unpin" else valid
            applied = [call_id for call_id in call_ids if call_id in resolvable]
            rejected = [call_id for call_id in call_ids if call_id not in resolvable]
            legacy_arg = {
                "pin": (_PIN_TOOL_RESULTS_ARG, "pin_prior"),
                "unpin": (_UNPIN_TOOL_RESULTS_ARG, "unpin_prior"),
                "request": (_CONTEXT_REQUEST_ARG, "request_prior_next"),
            }.get(manage_action)
            if legacy_arg is None:
                evidence_errors.append(f"invalid ManageEvidence action {manage_action!r}")
            elif applied:
                arg_name, legacy_action = legacy_arg
                fn_args[_EVIDENCE_ACTION_ARG] = legacy_action
                fn_args[arg_name] = applied
            else:
                evidence_errors.append(
                    f"ManageEvidence {manage_action!r} matched no call ids in this turn: "
                    f"{', '.join(rejected) or '(none given)'}"
                )
            _record_manage_evidence_result(
                state, str(tc_id or ""), manage_action, applied, rejected
            )
        raw_action = fn_args.pop(_EVIDENCE_ACTION_ARG, None)
        fn_args.pop(_EVIDENCE_REASON_ARG, None)
        action = str(raw_action or "").strip()
        if action:
            if action not in _EVIDENCE_ACTIONS:
                evidence_errors.append(f"invalid evidence_action {action!r}")
            else:
                evidence_actions.append(action)
                if action == "no_change_needed":
                    explicit_no_change = True

        raw = fn_args.pop(_CONTEXT_REQUEST_ARG, None)
        values = [] if raw is None else (raw if isinstance(raw, list) else [raw])
        for value in values:
            call_id = str(value).strip()
            if call_id and call_id in valid and call_id not in seen:
                seen.add(call_id)
                requested.append(call_id)
        if requested:
            evidence_actions.append("request_prior_next")

        raw_unpin = fn_args.pop(_UNPIN_TOOL_RESULTS_ARG, None)
        unpin_values = (
            []
            if raw_unpin is None
            else (raw_unpin if isinstance(raw_unpin, list) else [raw_unpin])
        )
        for value in unpin_values:
            call_id = str(value).strip()
            if call_id:
                to_unpin.add(call_id)
        if to_unpin:
            evidence_actions.append("unpin_prior")

        raw_pin = fn_args.pop(_PIN_TOOL_RESULTS_ARG, None)
        pin_values = (
            []
            if raw_pin is None
            else (raw_pin if isinstance(raw_pin, list) else [raw_pin])
        )
        current_call_id = str(tc_id).strip() if tc_id else ""
        pin_current = bool(fn_args.pop(_PIN_RESULT_ARG, False)) or action == "pin_current"
        if current_call_id and pin_current:
            pin_values.append(current_call_id)
        for value in pin_values:
            call_id = str(value).strip()
            if (
                call_id
                and (call_id == current_call_id or call_id in valid)
                and call_id not in to_pin
            ):
                to_pin.append(call_id)
        if pin_values:
            evidence_actions.append("pin_current" if current_call_id in to_pin else "pin_prior")

        if action == "pin_prior" and not raw_pin:
            evidence_errors.append(
                "Use ManageEvidence(action='pin', call_ids=[call_id,...]) to pin prior results."
            )
        if action == "unpin_prior" and not raw_unpin:
            evidence_errors.append(
                "Use ManageEvidence(action='unpin', call_ids=[call_id,...]) to unpin prior results."
            )
        if action == "request_prior_next" and not raw:
            evidence_errors.append(
                "Use ManageEvidence(action='request', call_ids=[call_id,...]) to retrieve prior results."
            )

    evidence_actions = list(dict.fromkeys(evidence_actions))
    if explicit_no_change and not any(a != "no_change_needed" for a in evidence_actions):
        turn_scratch(state)["_evidence_no_change_streak"] = (
            int(turn_scratch(state).get("_evidence_no_change_streak") or 0) + 1
        )
    elif evidence_actions:
        turn_scratch(state)["_evidence_no_change_streak"] = 0

    turn_scratch(state)["_tool_result_context_requested_call_ids"] = requested
    if to_unpin:
        pinned = [call_id for call_id in pinned if call_id not in to_unpin]
        pinned_seen = set(pinned)
    for call_id in to_pin:
        if call_id not in pinned_seen:
            pinned.append(call_id)
            pinned_seen.add(call_id)
    state["_tool_result_context_pinned_call_ids"] = pinned
    return {
        "has_decision": bool(evidence_actions or explicit_no_change),
        "actions": evidence_actions,
        "errors": evidence_errors,
    }


def _evidence_decision_block_results(
    batch: list[tuple[str, str, dict[str, Any]]],
    decision: dict[str, Any],
) -> list[dict[str, Any]] | None:
    errors = decision.get("errors") or []
    if errors:
        _log.info("ignoring invalid evidence decision: %s", " ".join(str(e) for e in errors))
    return None


def _dedup_args_from_chain_entry(entry: dict[str, Any]) -> str:
    try:
        args = json.loads(entry.get("arguments_json") or "{}")
    except (TypeError, ValueError):
        return ""
    if not isinstance(args, dict):
        return ""
    return _normalize_dedup_args(str(entry.get("name") or ""), args)


def _chain_entry_for_dedup_sig(
    state: dict[str, Any],
    fn_name: str,
    fn_args: dict[str, Any],
) -> dict[str, Any] | None:
    sig = _normalize_dedup_args(fn_name, fn_args)
    if not sig:
        return None
    for entry in reversed(state.get("_turn_function_chain") or []):
        if entry.get("name") != fn_name:
            continue
        if _dedup_args_from_chain_entry(entry) != sig:
            continue
        output = str(entry.get("output") or "")
        if not output or output.startswith("ERROR:") or output.startswith("BLOCKED:"):
            continue
        return entry
    return None


def _cached_tool_result_message(
    fn_name: str,
    call_id: str,
    output: str,
) -> str:
    """Return the cached body unchanged when a duplicate is hit."""
    return output


def _duplicate_tool_count(state: dict[str, Any], bucket: str, signature: str) -> int:
    counts: dict[str, int] = state.setdefault(bucket, {})
    counts[signature] = counts.get(signature, 0) + 1
    return counts[signature]


def _select_replay_kept_call_ids(
    state: dict[str, Any],
    chain: list[dict[str, Any]],
) -> set[str]:
    """Pick the explicit and recent evidence kept verbatim in model replay.

    Requested/manual pins are authoritative and may exceed the soft budget.
    Automatic pins and ordinary recency share the budget so a single oversized
    old read cannot crowd smaller working-set evidence out of context.

    Selection is monotonic within a turn: an entry demoted to a compacted stub
    stays demoted. Cursor keeps tool results verbatim in a flat append-only
    conversation and drops only the oldest whole entries at the real context
    window, which is what makes prompt-prefix caching work. Re-promoting an
    older entry rewrites the middle of the prompt and invalidates the cached
    prefix from that point on.

    Under `_replay_probe` the demotion record is a scratch copy, because the
    caller is only measuring how large a candidate budget would render. A trial
    that is never sent must not shrink the verbatim window for the turn.
    """
    return select_replay_kept_call_ids(
        state,
        chain,
        requested_ids=_requested_tool_result_call_ids(state),
        manual_pinned_ids=_manual_pinned_tool_result_call_ids(state),
        auto_pinned_ids=_auto_pinned_tool_result_call_ids(state),
    )


def _release_dedup_for_compacted_reads(
    state: dict[str, Any],
    chain: list[dict[str, Any]],
    kept_call_ids: set[str],
) -> None:
    """Release read/search dedup entries whose verbatim output was compacted out."""
    if not chain:
        return
    reads = state.get("_reads_this_turn")
    cache = state.get("_read_results_this_turn")
    search_dedup = state.get("_search_dedup")
    if not reads and not cache and not search_dedup:
        return
    cwd = state.get("working_dir") or os.getcwd()
    kept_read_sigs = {
        sig
        for entry in chain
        if str(entry.get("call_id") or "") in kept_call_ids
        for sig in [_read_signature_from_chain_entry(entry, cwd)]
        if sig is not None
    }
    kept_read_paths = {resolved for resolved, _start, _end in kept_read_sigs}
    for entry in chain:
        if entry.get("call_id") in kept_call_ids:
            continue
        name = entry.get("name") or ""
        args_raw = entry.get("arguments_json") or "{}"
        try:
            args = json.loads(args_raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict):
            continue
        if name == "Read":
            sig = _read_signature_from_args(args, cwd)
            if sig is None:
                continue
            resolved, _start, _end = sig
            if resolved in kept_read_paths:
                continue
            _invalidate_read_cache(resolved, state)
        elif name in _DEDUP_HARD_LIMITS and isinstance(search_dedup, dict):
            sig = _normalize_dedup_args(name, args)
            if sig:
                search_dedup.pop(sig, None)


def _refresh_auto_pinned_tool_results(state: dict[str, Any], cwd: str) -> None:
    """Keep latest useful evidence inline without relying on the model to pin it."""
    chain: list[dict[str, Any]] = state.get("_turn_function_chain") or []
    if not chain:
        state["_auto_pinned_tool_result_call_ids"] = []
        return
    latest_mutation = _latest_mutation_indexes_by_path(chain, cwd)
    seen_paths: set[str] = set()
    auto: list[str] = []
    used = 0
    for index, entry in reversed(list(enumerate(chain))):
        call_id = str(entry.get("call_id") or "")
        if not call_id or not _entry_has_successful_output(entry):
            continue
        name = str(entry.get("name") or "")
        if name not in {"Read", "MultiFileBulkStrReplace", "Write"}:
            continue
        resolved = _path_signature_from_chain_entry(entry, cwd)
        if not resolved or resolved in seen_paths:
            continue
        if name == "Read" and latest_mutation.get(resolved, -1) > index:
            continue
        cost = len(str(entry.get("output") or "")) + len(
            str(entry.get("arguments_json") or "")
        )
        if auto and used + cost > _AUTO_PIN_READ_BYTES_BUDGET:
            continue
        seen_paths.add(resolved)
        auto.append(call_id)
        used += cost
        if len(seen_paths) >= _AUTO_PIN_READ_PATH_LIMIT:
            break
    state["_auto_pinned_tool_result_call_ids"] = list(reversed(auto))
