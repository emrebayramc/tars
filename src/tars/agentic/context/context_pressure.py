from __future__ import annotations

import logging
import os
from typing import Any

from tars.agentic.context.iteration_input import _build_iteration_input
from tars.agentic.context.session_summary import _history_verbatim_tail_n, _run_session_summary_update
from tars.agentic.model.model_routing import _model_heavy, _model_strong
from tars.agentic.model.tpm_route import agentic_context_total_chars
from tars.agentic.turn.turn_state import _apply_replay_pressure_budget_if_needed
from tars.agentic.usage.cost_policy import (
    apply_model_policy,
    consume_pending_warnings,
    context_summarize_at_chars,
)
from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.agentic")

_CONTEXT_PRESSURE_TOTAL_CHARS = int(
    os.environ.get("TARS_CONTEXT_PRESSURE_TOTAL_CHARS") or "0"
)
_DEFAULT_CONTEXT_WINDOW_TOKENS = int(
    os.environ.get("TARS_DEFAULT_CONTEXT_WINDOW_TOKENS") or str(200_000)
)
_CONTEXT_PRESSURE_WINDOW_FRACTION = float(
    os.environ.get("TARS_CONTEXT_PRESSURE_WINDOW_FRACTION") or "0.70"
)
_DEFAULT_MAX_OUTPUT_TOKENS = int(
    os.environ.get("TARS_DEFAULT_MAX_OUTPUT_TOKENS") or str(128_000)
)
_CONTEXT_PRESSURE_COST_TIER_CHARS = int(
    os.environ.get("TARS_CONTEXT_PRESSURE_COST_TIER_CHARS") or str(900_000)
)


def _model_context_window_tokens(model: str) -> int:
    """Configured context window; provider SDKs do not supply model limits."""
    del model
    return _DEFAULT_CONTEXT_WINDOW_TOKENS


def _model_max_output_tokens(model: str) -> int:
    """Configured per-call output ceiling (model max, not a task budget)."""
    env_override = (os.environ.get("TARS_MAX_OUTPUT_TOKENS") or "").strip()
    if env_override.isdigit():
        return int(env_override)

    return _DEFAULT_MAX_OUTPUT_TOKENS


def _context_pressure_total_chars(state: dict[str, Any]) -> int:
    """Prompt-size threshold (chars) above which replay may be compacted.

    Tracks the active model's context window (~4 chars/token, kept under
    ``_CONTEXT_PRESSURE_WINDOW_FRACTION`` of it), then caps that with a
    cost-tier guardrail. GPT-5 long-context pricing begins far below the full
    context window, so waiting until window pressure alone lets replay grow into
    expensive-but-avoidable calls. An explicit ``_CONTEXT_PRESSURE_TOTAL_CHARS``
    (env or test override) wins when positive.

    The summarize cap is folded in as well. Above that cap the only other lever
    is ``_maybe_summarize_under_context_cap``, which can trim chat history but
    never the tool replay, so a threshold above it left a band where a
    replay-dominated prompt (580k chars on a resumed 1M-token-window model) was
    billed in full while history was deleted for nothing.
    """
    if _CONTEXT_PRESSURE_TOTAL_CHARS > 0:
        return _CONTEXT_PRESSURE_TOTAL_CHARS
    window = _model_context_window_tokens(str(state.get("_agentic_model") or ""))
    window_pressure = int(window * 4 * _CONTEXT_PRESSURE_WINDOW_FRACTION)
    threshold = min(window_pressure, _CONTEXT_PRESSURE_COST_TIER_CHARS)
    summarize_cap = context_summarize_at_chars()
    if summarize_cap > 0:
        threshold = min(threshold, summarize_cap)
    return threshold


def _model_context_capacity_chars(model: str) -> int:
    return int(_model_context_window_tokens(model) * 4 * _CONTEXT_PRESSURE_WINDOW_FRACTION)


def _ensure_model_context_capacity(model: str, total_chars: int) -> str:
    if total_chars <= _model_context_capacity_chars(model):
        return model
    for candidate in (_model_strong(), _model_heavy()):
        if candidate == model:
            continue
        if total_chars <= _model_context_capacity_chars(candidate):
            _log.warning(
                "model context guard: routing %s -> %s for %d chars",
                model,
                candidate,
                total_chars,
            )
            return candidate
    return model


def _apply_cost_model_policy(state: dict[str, Any], model: str, *, total_chars: int) -> str:
    selected, warnings = apply_model_policy(state, model, total_chars=total_chars)
    for warning in warnings:
        _log.info("cost_policy: %s", warning)
        on_progress = turn_resources(state).on_progress
        if callable(on_progress):
            on_progress(warning)
    return selected


def _consume_cost_policy_warnings(state: dict[str, Any], text: str) -> str:
    """Discard internal cost-policy notices before completing a user-facing response."""
    warnings = consume_pending_warnings(state)
    if warnings:
        _log.info(
            "cost_policy: suppressed %d internal warning(s) from final response",
            len(warnings),
        )
    return text


def _history_message_chars(messages: list[Any]) -> int:
    return sum(
        len(str(message.get("content") or ""))
        for message in messages
        if isinstance(message, dict)
    )


def _maybe_summarize_under_context_cap(
    state: dict[str, Any],
    *,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    user_text: str,
) -> list[dict[str, Any]]:
    """Synchronously summarize+trim when measured prompt chars exceed the cost cap.

    Only chat history can be trimmed here, so the trim is skipped unless dropping
    the older messages could actually bring the prompt back under the cap.
    Session `jYyuQYcxiYGhj9S7kpFg5ZoU` turn 567 shows why: a resumed turn built a
    580k-char prompt with 489k of tool replay, and trimming its ~8k of older
    history destroyed 30 messages without changing the billed prompt at all.
    Replay-dominated prompts belong to the replay pressure budget.
    """
    cap = context_summarize_at_chars()
    if cap <= 0:
        return input_items
    total = agentic_context_total_chars(instructions, input_items, tools=tools)
    if total < cap:
        return input_items
    if state.get("_cost_policy_context_summarized_for_chars") == total:
        return input_items

    history = state.get("history") or []
    verbatim_tail = _history_verbatim_tail_n()
    older = history[:-verbatim_tail] if len(history) > verbatim_tail else []
    older_chars = _history_message_chars(older)
    if not older or total - older_chars >= cap:
        state["_cost_policy_context_summarized_for_chars"] = total
        _log.info(
            "cost_policy: kept history at %d chars (cap=%d); trimmable history is only "
            "%d chars, so the replay budget owns this prompt",
            total,
            cap,
            older_chars,
        )
        return input_items

    last_summarized = int(state.get("_summary_msg_count") or 0)
    accepted = _run_session_summary_update(
        state, list(older), last_summarized, trim=True
    )
    if not accepted:
        return input_items
    state["_cost_policy_context_summarized_for_chars"] = total
    on_progress = turn_resources(state).on_progress
    if callable(on_progress):
        on_progress(
            "Older chat history was summarized to stay under the context cost cap."
        )
    _log.info(
        "cost_policy: synchronous context summarize at %d chars (cap=%d, history=%d)",
        total,
        cap,
        older_chars,
    )
    rebuilt = _build_iteration_input(state, user_text)
    return _apply_replay_pressure_budget_if_needed(
        state,
        instructions=instructions,
        input_items=rebuilt,
        user_text=user_text,
    )
