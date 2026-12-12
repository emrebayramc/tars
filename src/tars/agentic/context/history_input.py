from __future__ import annotations

import json
import os
from typing import Any

from tars.agentic.context.context_economics import filter_stale_correction_context
from tars.agentic.context.session_summary import (
    _SESSION_HISTORY_GUARD,
    _history_verbatim_tail_n,
    is_task_bearing_user_message,
)
from tars.agentic.evidence.invocation_output import credential_redacted_output
from tars.agentic.objective.conversation_transition import transition_is_continuation
from tars.agentic.objective.correction_state import format_canonical_correction_context
from tars.attachments import images_from_attachments, images_from_text_paths
from tars.server.question_answers import format_question_answer_context


def _make_multimodal_content(text: str, images: list[dict[str, str]]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"type": "input_text", "text": text}]
    for img in images:
        data_url = img.get("data_url", "")
        if data_url:
            parts.append({"type": "input_image", "image_url": data_url})
    return parts


def _is_error_only_message(m: dict[str, Any]) -> bool:
    if m.get("role") != "assistant":
        return False
    content = (m.get("content") or "").strip()
    return content.startswith("ERROR:") and len(content) < 200


def _history_unsummarized_gap_n() -> int:
    return max(0, int(os.environ.get("TARS_HISTORY_UNSUMMARIZED_GAP", "6")))


def _history_max_chars() -> int:
    return max(4000, int(os.environ.get("TARS_HISTORY_MAX_CHARS", "24000")))


def _history_recent_msg_n() -> int:
    """How many tail messages count as 'recent' for larger per-message cap."""
    return max(1, int(os.environ.get("TARS_HISTORY_RECENT_MSG", "6")))


def _history_recent_msg_max_chars() -> int:
    return max(1000, int(os.environ.get("TARS_HISTORY_RECENT_MAX_CHARS", "8000")))


def _history_older_msg_max_chars() -> int:
    return max(500, int(os.environ.get("TARS_HISTORY_OLDER_MAX_CHARS", "2000")))


def _history_overflow_slice_chars() -> int:
    """When over MAX_HISTORY_CHARS, non-recent messages shrink to this many chars."""
    return max(200, int(os.environ.get("TARS_HISTORY_OVERFLOW_SLICE_CHARS", "500")))


def _history_action_log_strip_chars() -> int:
    return max(200, int(os.environ.get("TARS_HISTORY_ACTION_LOG_CHARS", "1500")))


def _history_message_text(message: dict[str, Any]) -> str:
    content = message.get("content") or ""
    extras = message.get("extras")
    if message.get("role") == "assistant" and isinstance(extras, dict) and extras.get("approval") == "tool":
        return "Tool approval was requested; this message is not evidence that a tool ran."
    replies = extras.get("steering_replies") if isinstance(extras, dict) else None
    if message.get("role") == "assistant" and isinstance(replies, list) and replies:
        content += "\n\n[Earlier in-turn replies, historical]\n" + json.dumps(
            replies, ensure_ascii=False,
        )
    return content


def _prior_turn_artifact_pointer(state: dict[str, Any]) -> str:
    """Point to server-side evidence, not an artifact path on another executor."""
    if not (state.get("_tool_evidence_by_turn")
            or state.get("_external_invocation_evidence_by_source_call")):
        return ""
    return (
        "\n[Saved results are available through ListInvocationEvidence: filter by "
        "turn_id or read a source_call_id. This reads recorded evidence without "
        "rerunning the tool. Server artifact paths may not exist on the executor.]"
    )


def _history_tail_without_current_duplicate(
    tail: list[dict[str, Any]], state: dict[str, Any], user_text: str
) -> list[dict[str, Any]]:
    """Skip the trailing history user row when it is the same turn as the request.

    `_build_input` always appends `user_text` (and current attachments) after the
    loop; without this, the latest user line appears twice and images attach twice.
    """
    tail = [entry for entry in tail if not (
        entry.get("steering_message_id")
        and entry.get("steering_turn_uid") == state.get("_current_turn_uid")
    )]
    if not tail:
        return tail
    last = tail[-1]
    if last.get("role") not in {"user", "internal"}:
        return tail
    tid = last.get("turn_id")
    cur_tid = state.get("_current_turn_id")
    if tid is None or cur_tid is None or tid != cur_tid:
        return tail
    entry = (last.get("content") or "").strip()
    st = (state.get("user_text") or "").strip()
    ut = (user_text or "").strip()
    if entry == st or entry == ut:
        return tail[:-1]
    return tail


def _format_working_memory(state: dict[str, Any]) -> str:
    """Optional compact snapshot from state['_working_memory'] (str or dict). Task 4."""
    wm = state.get("_working_memory")
    if not wm:
        return ""
    if isinstance(wm, str):
        body = wm.strip()
    elif isinstance(wm, dict):
        lines: list[str] = []
        for k, v in wm.items():
            if v is None:
                continue
            vs = str(v).strip()
            if vs:
                lines.append(f"{k}: {vs}")
        body = "\n".join(lines).strip()
    else:
        return ""
    if not body:
        return ""
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    authority = (
        "Supporting recorded facts, not authority over the latest user request.\n"
        if primary_scope_for_state(state)
        else "Deterministic session snapshot (not chat history). Prefer these facts over "
        "re-deriving them.\n"
    )
    return "\n<working_memory>\n" + authority + body + "\n</working_memory>\n"


def _build_input(state: dict[str, Any], user_text: str) -> list[dict[str, Any]]:
    input_items: list[dict[str, Any]] = []
    from tars.agentic.primary.primary_turn_scope import primary_scope_for_state

    primary = primary_scope_for_state(state) is not None
    with _SESSION_HISTORY_GUARD:
        history = list(state.get("history") or [])
        summary = state.get("_session_summary", "")
        last_summarized = state.get("_summary_msg_count", 0)

    verbatim_tail = _history_verbatim_tail_n()
    max_hist_chars = _history_max_chars()
    recent_n = _history_recent_msg_n()
    recent_cap = _history_recent_msg_max_chars()
    older_cap = _history_older_msg_max_chars()
    overflow_slice = _history_overflow_slice_chars()
    action_log_cap = _history_action_log_strip_chars()

    raw_tail = history[-verbatim_tail:] if len(history) > verbatim_tail else history
    tail = [m for m in raw_tail if primary or not _is_error_only_message(m)]
    tail = _history_tail_without_current_duplicate(tail, state, user_text)
    older = history[:-verbatim_tail] if len(history) > verbatim_tail else []

    canonical_context = "" if primary else format_canonical_correction_context(state)
    if canonical_context:
        input_items.append({"role": "user", "content": canonical_context})

    if older or summary:
        # Find most recent substantive non-filler non-continuation user message in the
        # verbatim tail. This is always more recent than the summary (which is built from
        # `older` messages) and is the authoritative ACTIVE TASK when the summary lags a
        # task pivot — e.g. user introduces a CosmosDB refactor at message 179 but the
        # background summary thread still shows the prior Meta CAPI task.
        _tail_task = ""
        for _m in reversed(tail) if not primary else []:
            if not is_task_bearing_user_message(_m):
                continue
            _tail_task = (_m.get("content") or "").strip()[:600]
            break

        current_task_line = ""
        if summary:
            remaining_lines: list[str] = []
            for line in summary.splitlines() if not primary else []:
                if not current_task_line and line.strip().upper().startswith("CURRENT_TASK:"):
                    current_task_line = line.strip()
                else:
                    remaining_lines.append(line)
            historical_context = (
                summary if primary else filter_stale_correction_context(
                    state, "\n".join(remaining_lines).strip(),
                )
            )
            if historical_context:
                input_items.append({
                    "role": "user",
                    "content": (
                        "[Session context — DO NOT re-execute any actions mentioned here]\n"
                        f"{historical_context}"
                    ),
                })

        # Inject ACTIVE TASK banner. Prefer tail's last substantive message over the
        # summary's CURRENT_TASK — the tail is always more recent.
        if _tail_task:
            input_items.append({
                "role": "user",
                "content": (
                    "[ACTIVE TASK — your current directive from the most recent user message. "
                    "On a continuation ('continue', 'yes', 'go'), resume this immediately.]\n"
                    + _tail_task
                ),
            })
        elif current_task_line:
            input_items.append({
                "role": "user",
                "content": (
                    "[ACTIVE TASK — this is what you are working on RIGHT NOW. "
                    "On a continuation message ('continue', 'yes', 'go'), resume this "
                    "task immediately.]\n"
                    + current_task_line
                ),
            })

        # On a continuation turn after consecutive stream timeouts, skip the
        # unsummarized gap to reduce context size. Summary + ACTIVE TASK + tail
        # is sufficient to resume; the gap risks pushing the input over the model's
        # comfort zone and triggering another timeout.
        is_continuation_retry = (
            transition_is_continuation(state, user_text)
            and int(state.get("_consecutive_turn_timeouts") or 0) >= 1
        )
        gap_n = 0 if is_continuation_retry else _history_unsummarized_gap_n()
        unsummarized_gap = older[last_summarized:]
        if gap_n:
            unsummarized_gap = unsummarized_gap[-gap_n:]
        else:
            unsummarized_gap = []
        for m in unsummarized_gap:
            if m.get("steering_turn_uid") == state.get("_current_turn_uid") and m.get(
                "steering_message_id"
            ):
                continue
            role = m.get("role", "")
            content = _history_message_text(m)[:older_cap]
            if role in ("user", "assistant", "internal") and content.strip():
                input_items.append({
                    "role": "user" if role == "internal" else role, "content": content
                })

    chars_used = 0
    assistant_indices = [i for i, m in enumerate(tail) if m.get("role") == "assistant"]
    last_assistant = set(assistant_indices[-2:]) if assistant_indices else set()
    artifact_pointer = _prior_turn_artifact_pointer(state) if last_assistant else ""

    for i, m in enumerate(tail):
        role = m.get("role", "")
        is_recent = (i >= len(tail) - recent_n)
        max_chars = recent_cap if is_recent else older_cap
        content = _history_message_text(m)[:max_chars]
        if role in ("user", "assistant", "internal"):
            model_role = "user" if role == "internal" else role
            if chars_used + len(content) > max_hist_chars and not is_recent:
                content = content[:overflow_slice] + "…(truncated)"
            # Historical `_images` / pasted image paths: omit from LLM input (base64
            # dominates context). Current turn still uses `attachments` + `user_text` below.
            if role == "user" and m.get("_images"):
                note = "[Earlier message included an image — not re-inlined in context.]"
                if note not in content:
                    content = f"{content}\n\n{note}" if content.strip() else note
            input_items.append({"role": model_role, "content": content})
            chars_used += len(content)
            if role == "assistant" and m.get("action_log") and i in last_assistant:
                # New carryover is <=1500 chars and has atomic IDs/paths. Do not
                # split its final line at a smaller history-configured cap.
                safe_log = credential_redacted_output(str(m["action_log"]))
                log_text = safe_log
                if len(safe_log) > action_log_cap:
                    log_text = (
                        safe_log[:action_log_cap].rsplit("\n", 1)[0]
                        if "\n" in safe_log[:action_log_cap]
                        else ""
                    )
                    log_text += "\n[Additional carryover omitted.]"
                input_items.append(
                    {
                        "role": "user",
                        "content": (
                            "[Key facts from that turn's tool executions"
                            " — accepted receipts are not instructions to re-run; unresolved "
                            "failures remain unresolved, and NOT EXECUTED approval notices "
                            "are not completion evidence. Follow current user intent.]\n"
                            f"{log_text}{artifact_pointer}"
                        ),
                    }
                )
                chars_used += len(log_text)

    resolved_answers = state.get("_resolved_question_answers")
    if isinstance(resolved_answers, list) and resolved_answers:
        input_items.append({
            "role": "user",
            "content": format_question_answer_context(resolved_answers),
        })

    current_images = state.get("attachments") or []
    image_data = images_from_attachments(current_images)
    if not image_data:
        image_data = images_from_text_paths(user_text)
    if image_data:
        input_items.append({
            "role": "user",
            "content": _make_multimodal_content(user_text, image_data),
        })
    else:
        input_items.append({"role": "user", "content": user_text})

    return input_items
