from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from tars import model_provider
from tars.agentic.model.model_routing import _model_light
from tars.agentic.objective.objective_compatibility import objective_fence
from tars.agentic.usage._usage import record_usage
from tars.llm_request_capture import RequestCapture, request_capture
from tars.llm_utils import (
    assistant_completion_text,
    completion_kwargs_for_model,
    sampling_kwargs_for_model,
)

_log = logging.getLogger("tars.agentic")

def is_task_bearing_user_message(message: dict[str, Any]) -> bool:
    """A user message that can state the task: not a typed approval or a classified continuation."""
    from tars.server.confirmation import approval_command_kind

    text = (message.get("content") or "").strip()
    return (
        message.get("role") == "user"
        and bool(text)
        and not message.get("continuation_only")
        and approval_command_kind(text) is None
    )


def _substantive_user_messages_verbatim(
    messages: list[dict[str, Any]], *, limit: int, max_chars: int
) -> list[str]:
    """Pick the most recent task-bearing user messages, verbatim, most-recent last."""
    picked: list[str] = []
    for m in reversed(messages):
        if not is_task_bearing_user_message(m):
            continue
        picked.append((m.get("content") or "").strip()[:max_chars])
        if len(picked) >= limit:
            break
    picked.reverse()
    return picked


_SUMMARY_EVERY_N_MSGS = max(2, int(os.environ.get("TARS_SUMMARY_EVERY_N_MSGS", "10")))


def _with_current_directive(summary: str, latest_user_verbatim: list[str]) -> str:
    """Make the directive field deterministic rather than trusting a summary model."""
    if not latest_user_verbatim:
        return summary
    directive = f"LATEST_USER_DIRECTIVES: {json.dumps(latest_user_verbatim[-1])}"
    lines = summary.splitlines()
    for index, line in enumerate(lines):
        if line.strip().upper().startswith("LATEST_USER_DIRECTIVES:"):
            lines[index] = directive
            return "\n".join(lines)
    return "\n".join([*lines, directive])


# Only history/summary snapshots and publication use this guard, never inference or IO.
_SESSION_HISTORY_GUARD = threading.RLock()
_SUMMARY_INPUT_MAX_CHARS = 8000
_SUMMARY_SECTIONS = (
    "CURRENT_TASK", "PRIOR_TASKS", "LATEST_USER_DIRECTIVES", "PROGRESS",
    "CARRIED_STATE", "CORRECTIONS", "ERRORS", "DECISIONS",
)


@dataclass(frozen=True)
class _SummarySnapshot:
    history: list[dict[str, Any]]
    covered: list[dict[str, Any]]
    objective_revision: tuple
    summary: str
    count: int
    checkpoint: Callable[[], None] | None
    live: Callable[[], bool] | None


def _capture_summary_snapshot(
    state: dict[str, Any], older: list[dict[str, Any]], count: int
) -> _SummarySnapshot | None:
    with _SESSION_HISTORY_GUARD:
        history = state.get("history")
        summary = state.get("_session_summary", "")
        if (
            not isinstance(history, list) or not older
            or history[:len(older)] != older
            or not isinstance(summary, str)
            or not isinstance(count, int) or not 0 <= count <= len(older)
            or state.get("_summary_msg_count", 0) != count
            or (count and not summary)
            or state.get("_session_deleted")
        ):
            return None
        return _SummarySnapshot(
            history, deepcopy(older), objective_fence(state), summary, count,
            state.get("_session_checkpoint"), state.get("_session_summary_allowed"),
        )


def _commit_session_summary(
    state: dict[str, Any], snapshot: _SummarySnapshot, summary: str, *, trim: bool
) -> bool:
    with _SESSION_HISTORY_GUARD:
        history = state.get("history")
        if (
            state.get("_session_deleted")
            or (callable(snapshot.live) and not snapshot.live())
            or history is not snapshot.history
            or history[:len(snapshot.covered)] != snapshot.covered
            or objective_fence(state) != snapshot.objective_revision
            or state.get("_session_summary", "") != snapshot.summary
            or state.get("_summary_msg_count", 0) != snapshot.count
        ):
            _log.info("session summary result skipped because its snapshot is stale")
            return False
        if trim and any(
            entry.get("turn_uid") == state.get("_current_turn_uid")
            for entry in snapshot.covered if isinstance(entry, dict)
        ):
            _log.info("session summary cannot remove the active user source")
            return False
        state["_session_summary"] = summary
        state["_summary_msg_count"] = 0 if trim else len(snapshot.covered)
        if trim:
            # Keep the live tail, including messages appended during inference.
            del history[:len(snapshot.covered)]
    if callable(snapshot.checkpoint):
        try:
            snapshot.checkpoint()
        except Exception:
            _log.exception("session summary accepted but its checkpoint failed")
            raise
    return True


def _run_session_summary_update(
    state: dict[str, Any],
    older_snapshot: list[dict[str, Any]],
    last_summarized_count: int,
    *,
    trim: bool = False,
    snapshot: _SummarySnapshot | None = None,
    capture: RequestCapture | None = None,
) -> bool:
    """Return True only when the exact covered prefix and summary were published."""
    capture = capture or request_capture(state, "session_summary")
    snapshot = snapshot or _capture_summary_snapshot(
        state, older_snapshot, last_summarized_count
    )
    if snapshot is None:
        return False
    older_snapshot = snapshot.covered
    new_overflow = older_snapshot[snapshot.count:]
    existing_summary = snapshot.summary

    latest_user_verbatim = _substantive_user_messages_verbatim(
        older_snapshot, limit=1, max_chars=600
    )

    summary_input_parts: list[str] = []
    if latest_user_verbatim:
        summary_input_parts.append(
            "LATEST SUBSTANTIVE USER MESSAGE (ground truth; this is the CURRENT_TASK "
            "anchor). Copy it VERBATIM into LATEST_USER_DIRECTIVES — do not paraphrase, "
            "truncate, reorder, or add commentary to the text. If it is imperative "
            "(e.g. 'use X', 'switch to Y', 'provision Z', 'remove the existing W', "
            "'refactor'), treat it as a directive that SUPERSEDES everything earlier on "
            "the same topic."
        )
        for i, text in enumerate(latest_user_verbatim, start=1):
            summary_input_parts.append(f"[{i}] {text}")
        summary_input_parts.append("")

    if existing_summary:
        summary_input_parts.append(
            "EXISTING SUMMARY (may be stale; OVERRIDE its CURRENT_TASK / PRIOR_TASKS / "
            "ERRORS whenever the LATEST USER MESSAGES above contradict it):"
        )
        summary_input_parts.append(existing_summary + "\n")

    summary_input_parts.append(
        "NEW MESSAGES TO INCORPORATE (oldest first — secondary to the ground truth "
        "block at the top; use only to extract PROGRESS, CARRIED_STATE, CORRECTIONS, "
        "and unresolved ERRORS):"
    )
    for message in new_overflow:
        # Render every covered row in full, including action logs and attachments.
        # Declining an oversized prefix is safer than claiming clipped rows as covered.
        summary_input_parts.append(json.dumps(message, ensure_ascii=False))
    summary_input = "\n".join(summary_input_parts)
    if len(summary_input) > _SUMMARY_INPUT_MAX_CHARS:
        _log.info("session summary input exceeds budget — preserving history")
        return False

    model = _model_light()
    summary_kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a conversation summarizer for an AI coding assistant.\n"
                    "The conversation may pivot mid-session. RECENCY IS DISPOSITIVE: "
                    "later user directives REPLACE earlier ones unless the user "
                    "explicitly kept the old one.\n\n"
                    "Your input begins with a block titled 'LATEST SUBSTANTIVE USER "
                    "MESSAGE'. Treat that block as ground truth; it defines CURRENT_TASK. "
                    "If 'EXISTING SUMMARY' disagrees with it, the summary is wrong; move "
                    "its old CURRENT_TASK to PRIOR_TASKS.\n\n"
                    "Output these sections in this EXACT order, even if empty:\n"
                    "CURRENT_TASK: 1-3 sentences derived from the CURRENT_TASK anchor. "
                    "If the anchor is imperative (use X, switch to Y, provision Z, "
                    "remove the existing W, refactor, 'continue with next item: \"...\"'), "
                    "restate that directive. NEVER output a CURRENT_TASK drawn from a "
                    "message earlier than the anchor.\n"
                    "PRIOR_TASKS: one bullet per superseded task (what it was, one line). "
                    "Include the prior CURRENT_TASK from the existing summary if it was "
                    "replaced. Write 'none' if there are no prior tasks.\n"
                    "LATEST_USER_DIRECTIVES: only the CURRENT_TASK anchor VERBATIM, "
                    "quoted, on one line. Do not retain completed, superseded, or historical "
                    "directives.\n"
                    "PROGRESS: bullets, only for the CURRENT_TASK. Cite concrete evidence "
                    "(file paths, commands, commits). If there is no evidence yet, write "
                    "'none yet'. Do NOT list progress for superseded tasks.\n"
                    "CARRIED_STATE: durable side effects and facts from any task that may "
                    "affect future work, even if the task was superseded: local file edits, "
                    "uncommitted changes, new files, commits, branches, PRs, deployments, "
                    "running jobs, approved gates, and known dirty-worktree contamination. "
                    "Always distinguish local implementation from committed, PR'd, merged, "
                    "or deployed work. Never convert 'not committed/delivered' into 'not "
                    "implemented'. Write 'none' if empty.\n"
                    "CORRECTIONS: any user corrections or negative feedback, VERBATIM.\n"
                    "ERRORS: only unresolved errors that still block CURRENT_TASK. Drop "
                    "any 'blocked pending your decision' item if a later user message "
                    "answered it. Write 'none' if there are no unresolved errors.\n"
                    "DECISIONS: key technical decisions that apply to CURRENT_TASK.\n\n"
                    "Rules:\n"
                    "- Be concise. Every token counts.\n"
                    "- NEVER lose user corrections — preserve word-for-word.\n"
                    "- Never invent progress.\n"
                    "- Do NOT add sections, preambles, or 'Next steps I need from you' "
                    "blocks. The schema above is the whole output."
                ),
            },
            {"role": "user", "content": summary_input},
        ],
        **sampling_kwargs_for_model(model, temperature=0.0),
        "force_timeout": 30,
        "drop_params": True,
        **completion_kwargs_for_model(
            model,
            short_output_tokens=1500,
            reasoning_effort="none",
            reasoning_completion_tokens=8192,
        ),
    }

    _llm_pool = ThreadPoolExecutor(max_workers=1)
    _llm_future = _llm_pool.submit(
        model_provider.completion, **summary_kwargs,
        request_capture=capture,
    )
    try:
        resp = _llm_future.result(timeout=60)
    except (TimeoutError, concurrent.futures.TimeoutError):
        _log.warning("session summary LLM timed out — skipping summary update")
        return False
    except Exception:
        _log.warning("session summary LLM failed — skipping summary update", exc_info=True)
        return False
    finally:
        _llm_pool.shutdown(wait=False)

    record_usage(state, model=model, usage=getattr(resp, "usage", None))
    try:
        choice0 = resp.choices[0]
        if getattr(choice0, "finish_reason", None) != "stop":
            _log.warning("session summary LLM did not finish normally — preserving history")
            return False
        summary = assistant_completion_text(choice0.message).strip()
    except (AttributeError, IndexError, KeyError, TypeError):
        _log.warning("session summary LLM returned malformed content", exc_info=True)
        return False
    if not summary:
        _log.warning("session summary LLM returned empty content — preserving history")
        return False
    summary = _with_current_directive(summary, latest_user_verbatim)
    sections = [
        line.split(":", 1)[0].strip().upper()
        for line in summary.splitlines()
        if line.split(":", 1)[0].strip().upper() in _SUMMARY_SECTIONS
    ]
    if sections != list(_SUMMARY_SECTIONS):
        _log.warning("session summary LLM returned malformed sections — preserving history")
        return False
    if not _commit_session_summary(state, snapshot, summary, trim=trim):
        return False
    current_task_line = ""
    for line in summary.splitlines():
        if line.strip().upper().startswith("CURRENT_TASK:"):
            current_task_line = line.strip()[:240]
            break
    _log.info(
        "session summary updated: %d msgs summarized, %d chars (model=%s) | %s",
        len(older_snapshot),
        len(summary),
        model,
        current_task_line or "CURRENT_TASK: (not emitted)",
    )
    return True


def _history_verbatim_tail_n() -> int:
    """Messages kept verbatim at end of history before overflow summary (task 4)."""
    return max(2, int(os.environ.get("TARS_HISTORY_VERBATIM_TAIL", "10")))


def fire_session_summary_background(state: dict[str, Any]) -> None:
    """Fire a non-blocking background thread to update the session summary every
    _SUMMARY_EVERY_N_MSGS new overflow messages. The current turn never waits on
    it — it reads whatever cached summary is already in state["_session_summary"].
    """
    history = state.get("history") or []
    verbatim_tail = _history_verbatim_tail_n()
    older = history[:-verbatim_tail] if len(history) > verbatim_tail else []
    if not older:
        return
    last_summarized_count = state.get("_summary_msg_count", 0)
    if len(older) - last_summarized_count < _SUMMARY_EVERY_N_MSGS:
        return
    existing_thread: threading.Thread | None = state.get("_summary_thread")
    if existing_thread is not None and existing_thread.is_alive():
        _log.debug("session summary background thread still running, skipping trigger")
        return
    snapshot = _capture_summary_snapshot(state, older, last_summarized_count)
    if snapshot is None:
        return
    capture = request_capture(state, "session_summary")

    def _bg() -> None:
        try:
            _run_session_summary_update(
                state, snapshot.covered, snapshot.count, snapshot=snapshot, capture=capture,
            )
        except Exception:
            _log.warning("background session summary failed", exc_info=True)

    t = threading.Thread(target=_bg, daemon=True, name="tars-session-summary")
    state["_summary_thread"] = t
    t.start()
    _log.debug(
        "session summary background thread started (new_msgs=%d)",
        len(older) - last_summarized_count,
    )
