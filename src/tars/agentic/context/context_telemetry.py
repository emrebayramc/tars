"""Context/input breakdown telemetry for agentic Responses API calls."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

from tars.agentic.context.context_attribution import usage_attribution
from tars.agentic.context.context_economics import compact_into_turn_caps, compute_run_token_estimates
from tars.agentic.context.context_telemetry_dashboard import context_economics_dashboard_payload
from tars.agentic.usage._usage import estimate_cost_usd
from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.agentic.context")

_PREFIX_SESSION = "[Session context"
_PREFIX_LEDGER = "[ACTIONS ALREADY EXECUTED"
_PREFIX_PRIOR_TOOLS = "[Key facts from that turn's tool executions"
_PREFIX_TIMEOUT = "[IMPORTANT — Work already done"
_PREFIX_CONTEXT_DEDUP = "[TARS_CONTEXT_DEDUP —"
_PREFIX_TOOL_MANIFEST = "[TOOL RESULT MANIFEST"
_CONTEXT_INSPECTOR_LIMIT = 120
_PROMPT_SNAPSHOT_LIMIT = 120
_CONTEXT_INSPECTOR_BUCKETS = (
    ("instructions", "instructions_chars"),
    ("session_summary", "session_summary_chars"),
    ("chat_user", "chat_user_chars"),
    ("chat_assistant", "chat_assistant_chars"),
    ("prior_turn_tools", "prior_turn_tool_strips_chars"),
    ("timeout_evidence", "timeout_evidence_chars"),
    ("dedup_pointer", "dedup_pointer_chars"),
    ("tool_manifest", "tool_manifest_chars"),
    ("action_ledger", "action_ledger_chars"),
    ("tool_replay", "tool_replay_chars"),
    ("tool_schema", "tool_schema_chars"),
    ("unknown", "unknown_message_chars"),
)


def _role_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "input_text":
                parts.append(block.get("text") or "")
        return "\n".join(parts)
    return ""


def _role_message_metrics(content: Any) -> tuple[int, int]:
    """Return (text_chars, input_image_block_count)."""
    if isinstance(content, str):
        return len(content), 0
    if isinstance(content, list):
        text_chars = 0
        images = 0
        for block in content:
            if isinstance(block, dict) and block.get("type") == "input_text":
                text_chars += len(block.get("text") or "")
            elif isinstance(block, dict) and block.get("type") == "input_image":
                images += 1
        return text_chars, images
    return 0, 0


def _tool_schema_chars(tools: list[dict[str, Any]] | None) -> int:
    if not tools:
        return 0
    try:
        return len(json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    except (TypeError, ValueError):
        return len(str(tools))


def breakdown_agentic_input(
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Count UTF-8 chars by bucket (rough proxy for tokens; divide by ~4 for English estimate).

    Buckets match TARS assembly order in `_build_input` / `_build_iteration_input`:
    - session_summary: synthetic user block from overflow summary
    - chat_user / chat_assistant: normal transcript turns (includes final user message)
    - prior_turn_tool_strips: per-turn "[Key facts from tool executions…]" injections
    - timeout_evidence: timeout-recovery injection (full excerpt when replay absent)
    - dedup_pointer: short pointer when replay already carries tool outputs (task 2)
    - action_ledger: action ledger injection after replay, preserving prefix cache
    - tool_replay: function_call + function_call_output items
    """
    out: dict[str, int] = {
        "instructions_chars": len(instructions or ""),
        "session_summary_chars": 0,
        "chat_user_chars": 0,
        "chat_assistant_chars": 0,
        "prior_turn_tool_strips_chars": 0,
        "timeout_evidence_chars": 0,
        "dedup_pointer_chars": 0,
        "tool_manifest_chars": 0,
        "action_ledger_chars": 0,
        "tool_replay_chars": 0,
        "tool_schema_chars": _tool_schema_chars(tools),
        "unknown_message_chars": 0,
        "input_image_blocks": 0,
    }

    for item in input_items:
        t = item.get("type")
        if t == "function_call":
            out["tool_replay_chars"] += len(item.get("arguments") or "")
            out["tool_replay_chars"] += len(item.get("name") or "")
        elif t == "function_call_output":
            n, imgs = _role_message_metrics(item.get("output"))
            out["tool_replay_chars"] += n
            out["input_image_blocks"] += imgs
        elif item.get("role") in ("user", "assistant"):
            text = _role_message_text(item.get("content"))
            n, imgs = _role_message_metrics(item.get("content"))
            out["input_image_blocks"] += imgs
            if text.startswith(_PREFIX_SESSION):
                out["session_summary_chars"] += n
            elif text.startswith(_PREFIX_LEDGER):
                out["action_ledger_chars"] += n
            elif text.startswith(_PREFIX_PRIOR_TOOLS):
                out["prior_turn_tool_strips_chars"] += n
            elif text.startswith(_PREFIX_CONTEXT_DEDUP):
                out["dedup_pointer_chars"] += n
            elif text.startswith(_PREFIX_TOOL_MANIFEST):
                out["tool_manifest_chars"] += n
            elif text.startswith(_PREFIX_TIMEOUT):
                out["timeout_evidence_chars"] += n
            elif item.get("role") == "user":
                out["chat_user_chars"] += n
            else:
                out["chat_assistant_chars"] += n
        else:
            out["unknown_message_chars"] += len(str(item))

    parts = (
        out["instructions_chars"]
        + out["session_summary_chars"]
        + out["chat_user_chars"]
        + out["chat_assistant_chars"]
        + out["prior_turn_tool_strips_chars"]
        + out["timeout_evidence_chars"]
        + out["dedup_pointer_chars"]
        + out["tool_manifest_chars"]
        + out["action_ledger_chars"]
        + out["tool_replay_chars"]
        + out["tool_schema_chars"]
        + out["unknown_message_chars"]
    )
    out["total_chars"] = parts
    out["approx_input_tokens_div4"] = max(1, parts // 4)
    return out


def log_and_span_context_breakdown(
    *,
    session_id: str,
    iteration: int,
    attempt: int,
    instructions: str,
    input_items: list[dict[str, Any]],
    span: Any | None,
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Compute breakdown, emit INFO log, attach numeric attributes to span when present."""
    bd = breakdown_agentic_input(instructions, input_items, tools=tools)
    _log.info(
        "context_breakdown sid=%s iter=%d attempt=%d "
        "instr=%d session=%d ledger=%d manifest=%d dedup=%d timeout_ev=%d prior_tools=%d "
        "chat_u=%d chat_a=%d replay=%d tools=%d unknown=%d images=%d total=%d ~in_tok/4=%d",
        session_id,
        iteration,
        attempt,
        bd["instructions_chars"],
        bd["session_summary_chars"],
        bd["action_ledger_chars"],
        bd["tool_manifest_chars"],
        bd["dedup_pointer_chars"],
        bd["timeout_evidence_chars"],
        bd["prior_turn_tool_strips_chars"],
        bd["chat_user_chars"],
        bd["chat_assistant_chars"],
        bd["tool_replay_chars"],
        bd["tool_schema_chars"],
        bd["unknown_message_chars"],
        bd["input_image_blocks"],
        bd["total_chars"],
        bd["approx_input_tokens_div4"],
    )
    if span is not None:
        span.set_attribute("agentic.context.instructions_chars", bd["instructions_chars"])
        span.set_attribute("agentic.context.session_summary_chars", bd["session_summary_chars"])
        span.set_attribute("agentic.context.action_ledger_chars", bd["action_ledger_chars"])
        span.set_attribute("agentic.context.tool_manifest_chars", bd["tool_manifest_chars"])
        span.set_attribute("agentic.context.dedup_pointer_chars", bd["dedup_pointer_chars"])
        span.set_attribute("agentic.context.timeout_evidence_chars", bd["timeout_evidence_chars"])
        span.set_attribute(
            "agentic.context.prior_turn_tool_strips_chars",
            bd["prior_turn_tool_strips_chars"],
        )
        span.set_attribute("agentic.context.chat_user_chars", bd["chat_user_chars"])
        span.set_attribute("agentic.context.chat_assistant_chars", bd["chat_assistant_chars"])
        span.set_attribute("agentic.context.tool_replay_chars", bd["tool_replay_chars"])
        span.set_attribute("agentic.context.tool_schema_chars", bd["tool_schema_chars"])
        span.set_attribute("agentic.context.unknown_message_chars", bd["unknown_message_chars"])
        span.set_attribute("agentic.context.total_chars", bd["total_chars"])
        span.set_attribute(
            "agentic.context.approx_input_tokens_div4",
            bd["approx_input_tokens_div4"],
        )
        span.set_attribute("agentic.context.input_image_blocks", bd["input_image_blocks"])
    return bd


def _metric_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    return value if isinstance(value, int) else 0


def _approx_tokens(chars: int) -> int:
    return 0 if chars <= 0 else max(1, chars // 4)


def _context_inspector_turn_key(turn_id: Any) -> str | None:
    return str(turn_id) if isinstance(turn_id, int) else None


def _touch_context_inspector(state: dict[str, Any]) -> None:
    state["_context_inspector_version"] = int(state.get("_context_inspector_version") or 0) + 1
    signal_fn = turn_resources(state).signal_sse
    if signal_fn:
        signal_fn()


def reset_context_inspector(state: dict[str, Any]) -> None:
    state["_context_inspector"] = []
    _touch_context_inspector(state)


def context_inspector_payload(state: dict[str, Any]) -> dict[str, Any]:
    records = state.get("_context_inspector")
    return {
        "version": int(state.get("_context_inspector_version") or 0),
        "records": records if isinstance(records, list) else [],
        "dashboard": context_economics_dashboard_payload(state),
    }


def _jsonable_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _prompt_snapshot_limit() -> int:
    raw = (os.environ.get("TARS_PROMPT_SNAPSHOT_LIMIT") or "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return _PROMPT_SNAPSHOT_LIMIT


def _touch_prompt_snapshots(state: dict[str, Any]) -> None:
    state["_prompt_snapshots_version"] = int(state.get("_prompt_snapshots_version") or 0) + 1
    signal_fn = turn_resources(state).signal_sse
    if signal_fn:
        signal_fn()


def append_prompt_snapshot(
    state: dict[str, Any],
    *,
    turn_id: Any,
    iteration: int,
    attempt: int,
    model: str,
    effort: str,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    breakdown: dict[str, int],
    previous_response_id: str | None = None,
    chain: dict[str, Any] | None = None,
    cache_prefix: dict[str, Any] | None = None,
) -> None:
    """Persist the exact Responses API prompt payload sent for a model call."""
    buckets = {label: _metric_int(breakdown, key) for label, key in _CONTEXT_INSPECTOR_BUCKETS}
    record: dict[str, Any] = {
        "iteration": iteration,
        "attempt": attempt,
        "model": model,
        "reasoning_effort": effort,
        "instructions": instructions or "",
        "input": _jsonable_copy(input_items),
        "tools": _jsonable_copy(tools or []),
        "buckets": buckets,
        "total_chars": _metric_int(breakdown, "total_chars"),
        "approx_input_tokens": _metric_int(breakdown, "approx_input_tokens_div4"),
    }
    if isinstance(cache_prefix, dict):
        record["cache_prefix"] = _jsonable_copy(cache_prefix)
    if isinstance(turn_id, int):
        record["turn_id"] = turn_id
    if previous_response_id:
        record["previous_response_id"] = previous_response_id
    if isinstance(chain, dict) and chain:
        record["chain"] = {
            "chained": bool(chain.get("chained")),
            "next_input": str(chain.get("next_input") or ""),
            "skip_reason": str(chain.get("skip_reason") or ""),
        }

    records = state.get("_prompt_snapshots")
    if not isinstance(records, list):
        records = []
        state["_prompt_snapshots"] = records
    records.append(record)
    limit = _prompt_snapshot_limit()
    if len(records) > limit:
        del records[:-limit]

    # Proactively compact older snapshots into a bounded carryover capsule so
    # growth pressure is handled before the summarize-on-cap threshold.
    try:
        compact_into_turn_caps(state)
    except Exception:
        _log.debug("context economics compaction skipped", exc_info=True)

    records = state.get("_prompt_snapshots")
    if not isinstance(records, list):
        records = []
        state["_prompt_snapshots"] = records

    # Rebuild the per-turn mapping from the canonical, capped top-level
    # prompt snapshots so the per-turn store cannot grow unbounded.
    # `_prompt_snapshots` is treated as the canonical bounded list; `_prompt_snapshots_by_turn`
    # becomes a derived, bounded, grouped view.
    new_by_turn: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        tid = rec.get("turn_id")
        if isinstance(tid, int):
            key = str(tid)
            new_by_turn.setdefault(key, []).append(rec)
    state["_prompt_snapshots_by_turn"] = new_by_turn
    _touch_prompt_snapshots(state)


def append_context_inspector_record(
    state: dict[str, Any],
    *,
    turn_id: Any,
    iteration: int,
    attempt: int,
    breakdown: dict[str, int],
    chain: dict[str, Any] | None = None,
    replay_metrics: dict[str, int] | None = None,
) -> None:
    buckets = {label: _metric_int(breakdown, key) for label, key in _CONTEXT_INSPECTOR_BUCKETS}
    bucket_token_estimates = {label: _approx_tokens(chars) for label, chars in buckets.items()}
    record: dict[str, Any] = {
        "iteration": iteration,
        "attempt": attempt,
        "total_chars": _metric_int(breakdown, "total_chars"),
        "approx_input_tokens": _metric_int(breakdown, "approx_input_tokens_div4"),
        "input_image_blocks": _metric_int(breakdown, "input_image_blocks"),
        "buckets": buckets,
        "bucket_approx_input_tokens": bucket_token_estimates,
    }
    if isinstance(replay_metrics, dict):
        record["revision_replay"] = {
            key: int(value)
            for key, value in replay_metrics.items()
            if isinstance(value, int)
        }
    if isinstance(turn_id, int):
        record["turn_id"] = turn_id
    if isinstance(chain, dict) and chain:
        record["chain"] = {
            "chained": bool(chain.get("chained")),
            "next_input": str(chain.get("next_input") or ""),
            "skip_reason": str(chain.get("skip_reason") or ""),
            "previous_response_id": str(chain.get("previous_response_id") or ""),
        }
    records = state.get("_context_inspector")
    if not isinstance(records, list):
        records = []
        state["_context_inspector"] = records
    records.append(record)
    if len(records) > _CONTEXT_INSPECTOR_LIMIT:
        del records[:-_CONTEXT_INSPECTOR_LIMIT]
    turn_key = _context_inspector_turn_key(turn_id)
    if turn_key is not None:
        state.setdefault("_context_inspector_by_turn", {})[turn_key] = list(records)
    _touch_context_inspector(state)


def update_context_inspector_attempt(
    state: dict[str, Any], *, turn_id: Any, iteration: int, attempt: int,
    duration_seconds: float, first_event_seconds: float | None, error: BaseException | None,
) -> None:
    records = state.get("_context_inspector")
    if not isinstance(records, list):
        return
    record = next((
        item for item in reversed(records)
        if item.get("iteration") == iteration and item.get("attempt") == attempt
        and item.get("turn_id") == turn_id
    ), None)
    if record is None:
        return
    record["provider_attempt"] = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "duration_seconds": round(duration_seconds, 3),
        "first_event_seconds": round(first_event_seconds, 3)
        if first_event_seconds is not None else None,
        "outcome": "completed" if error is None else
        "timeout" if isinstance(error, TimeoutError) else "error",
        "error_type": type(error).__name__ if error is not None else None,
    }
    turn_key = _context_inspector_turn_key(turn_id)
    if turn_key is not None:
        state.setdefault("_context_inspector_by_turn", {})[turn_key] = list(records)
    _touch_context_inspector(state)


def update_context_inspector_usage(
    state: dict[str, Any],
    *,
    turn_id: Any,
    iteration: int,
    attempt: int,
    model: str,
    input_tokens: int,
    cached_input_tokens: int,
    cache_hit_pct: int,
    output_tokens: int,
    recorded_at: str | None = None,
) -> None:
    records = state.get("_context_inspector")
    if not isinstance(records, list):
        return
    turn_key = _context_inspector_turn_key(turn_id)
    for record in reversed(records):
        if not isinstance(record, dict):
            continue
        if record.get("iteration") != iteration or record.get("attempt") != attempt:
            continue
        if turn_key is not None and record.get("turn_id") != turn_id:
            continue
        uncached_input_tokens = max(0, input_tokens - cached_input_tokens)
        estimated_cost = estimate_cost_usd(
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
        )
        attribution = usage_attribution(
            record, model=model, input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens, output_tokens=output_tokens,
        )
        # First persist concrete usage on the matched record, then derive
        # run-level economics so the current turn is included.
        record.update(
            {
                "model": model,
                "input_tokens": input_tokens,
                "cached_input_tokens": cached_input_tokens,
                "uncached_input_tokens": uncached_input_tokens,
                "cache_hit_pct": cache_hit_pct,
                "output_tokens": output_tokens,
                "estimated_cost_usd": estimated_cost,
                "recorded_at": recorded_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                # Explicitly preserve actual totals so exports can answer
                # "why expensive?" without falling back to char-only proxies.
                "actual_input_tokens": input_tokens,
                "actual_uncached_input_tokens": uncached_input_tokens,
                "actual_output_tokens": output_tokens,
                "actual_estimated_cost_usd": estimated_cost,
                **attribution,
            }
        )

        replay = record.get("revision_replay")
        if isinstance(replay, dict):
            matching_records = [
                item
                for item in records
                if isinstance(item, dict)
                and (turn_key is None or item.get("turn_id") == turn_id)
                and item.get("model")
            ]
            replay["agentic_model_calls_so_far"] = len(matching_records)
            replay["agentic_estimated_cost_usd_so_far"] = round(
                sum(
                    float(item["estimated_cost_usd"])
                    for item in matching_records
                    if isinstance(item.get("estimated_cost_usd"), (int, float))
                ),
                6,
            )

        # Compute run-level naive/actual/efficiency estimates after the current
        # record has concrete token fields.
        run_est = compute_run_token_estimates(state)
        economics_state = state.get("_context_economics")
        if not isinstance(economics_state, dict):
            economics_state = {}

        record.update(
            {
                # Run-level economics (Meterless-style)
                "run_naive_tokens_estimate": run_est.get("naive_total"),
                "run_actual_tokens_total": run_est.get("actual_total"),
                "run_efficiency_pct": run_est.get("efficiency_pct"),
                # Carryover compaction telemetry.
                "carryover_auto_compact_runs": int(economics_state.get("auto_compact_runs") or 0),
                "carryover_auto_compact_compacted_snapshots": int(
                    economics_state.get("auto_compact_compacted_snapshots") or 0
                ),
                "carryover_target_pct": economics_state.get("carryover_target_pct"),
                "carryover_last_compaction": economics_state.get("last_compaction"),
            }
        )
        _log.info(
            "context_usage sid_turn=%s iter=%d attempt=%d model=%s "
            "input=%d cached=%d uncached=%d output=%d cost_usd=%s "
            "run_eff=%s compact_runs=%d",
            turn_key or "",
            iteration,
            attempt,
            model,
            input_tokens,
            cached_input_tokens,
            uncached_input_tokens,
            output_tokens,
            "unknown" if estimated_cost is None else f"{estimated_cost:.6f}",
            run_est.get("efficiency_pct"),
            int(economics_state.get("auto_compact_runs") or 0),
        )
        if turn_key is not None:
            state.setdefault("_context_inspector_by_turn", {})[turn_key] = list(records)
        try:
            from tars.hooks import get_registry

            get_registry().emit_event(
                "context.usage.updated",
                state,
                {
                    "turn_id": turn_id if isinstance(turn_id, int) else None,
                    "iteration": iteration,
                    "attempt": attempt,
                    "model": model,
                    "input_tokens": input_tokens,
                    "cached_input_tokens": cached_input_tokens,
                    "output_tokens": output_tokens,
                },
            )
        except Exception:
            _log.debug("context usage hook event failed", exc_info=True)
        _touch_context_inspector(state)
        return
