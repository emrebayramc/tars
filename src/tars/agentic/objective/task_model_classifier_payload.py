from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from tars.agentic.evidence.invocation_evidence_index import invocation_digest
from tars.agentic.model.model_routing import _has_active_work_context
from tars.agentic.objective.conversation_transition import active_constraint_refs


def _compact_text(value: Any, *, max_chars: int = 280) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _recent_history_message(
    state: dict[str, Any] | None,
    *,
    role: Literal["user", "assistant"],
    skip_turn_id: int | None = None,
    max_chars: int = 280,
) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    history = state.get("history")
    if not isinstance(history, list):
        return {}
    for message in reversed(history):
        if not isinstance(message, dict) or str(message.get("role") or "") != role:
            continue
        if skip_turn_id is not None and message.get("turn_id") == skip_turn_id:
            continue
        return {
            "turn_id": message.get("turn_id"),
            "content": _compact_text(message.get("content") or "", max_chars=max_chars),
            "action_log": _compact_text(message.get("action_log") or "", max_chars=2000),
        }
    return {}


def _user_request_preview(user_text: str, *, max_chars: int = 6000) -> str:
    text = (user_text or "").strip()
    if len(text) <= max_chars:
        return text
    head = text[:max_chars].rstrip()
    return f"{head}\n\n[... reference material truncated; total {len(text)} chars ...]"


def _prior_turn_packet(state: dict[str, Any]) -> dict[str, Any]:
    turns = state.get("turns")
    if not isinstance(turns, list):
        return {}
    current_turn_id = state.get("_current_turn_id")
    for turn in reversed(turns):
        if not isinstance(turn, dict) or turn.get("turn_id") == current_turn_id:
            continue
        extras = turn.get("extras") or {}
        assessment = extras.get("delivery_assessment") or {}
        next_action = extras.get("next_action")
        return {
            "turn_id": turn.get("turn_id"),
            "status": turn.get("status"),
            "reason": _compact_text(turn.get("reason") or "", max_chars=500),
            "assistant_text": _compact_text(
                turn.get("assistant_text") or "", max_chars=2000
            ),
            "delivery_status": assessment.get("status"),
            "remaining": _compact_text(assessment.get("remaining") or "", max_chars=400),
            "next_action": next_action if isinstance(next_action, dict) else None,
        }
    return {}


def _prior_tool_evidence_digest(
    state: dict[str, Any], prior_assistant: dict[str, Any]
) -> list[dict[str, Any]]:
    turn_id = prior_assistant.get("turn_id")
    by_turn = state.get("_tool_evidence_by_turn")
    if turn_id is None or not isinstance(by_turn, dict):
        return []
    entries = by_turn.get(str(turn_id))
    if not isinstance(entries, list):
        return []
    digest: list[dict[str, Any]] = []
    for entry in entries[-8:]:
        if not isinstance(entry, dict):
            continue
        digest.append(
            {
                "call_id": str(entry.get("call_id") or "")[:120],
                "name": str(entry.get("name") or "")[:80],
                "status": "failed"
                if any(entry.get(key) is True for key in ("is_error", "error", "failed"))
                else "completed",
                "result": _compact_text(
                    entry.get("output") or entry.get("result") or "", max_chars=500
                ),
            }
        )
    return digest


def _bounded_transition_state(state: dict[str, Any]) -> dict[str, Any]:
    transition = state.get("_conversation_transition")
    if not isinstance(transition, dict):
        return {}
    allowed = (
        "turn_id",
        "scope",
        "primary_claim",
        "supporting_evidence_refs",
        "secondary_claims",
        "unresolved_attribution",
        "last_transition",
        "objective_update",
        "analysis_tracking",
        "new_evidence_relation",
        "response_constraints",
        "rationale",
        "evidence_fingerprint",
    )
    return {key: transition[key] for key in allowed if key in transition}


def _build_payload(user_text: str, state: dict[str, Any] | None) -> dict[str, Any]:
    st = state or {}
    mode_picker = str(st.get("_mode_picker") or st.get("_mode") or "auto").strip().lower()
    compact_user = " ".join((user_text or "").split())
    current_turn_raw = st.get("_current_turn_id")
    current_turn_id = current_turn_raw if isinstance(current_turn_raw, int) else None
    previous_assistant = _recent_history_message(
        st,
        role="assistant",
        max_chars=4000,
    )
    prior_evidence = _prior_tool_evidence_digest(st, previous_assistant)
    invocation_evidence, invocation_omitted = invocation_digest(st, prior_evidence)
    payload = {
        "user_request": _user_request_preview(user_text),
        "latest_request_priority": (
            "Complete this request's explicit step. Earlier read-only scope, suggested next "
            "actions, and unfinished broader goals are context, not replacements for it."
        ),
        "objective_current_turn_uid": str(st.get("_current_turn_uid") or ""),
        "user_request_total_chars": len(user_text or ""),
        "user_request_word_count": len(compact_user.split()) if compact_user else 0,
        "user_request_line_count": len((user_text or "").splitlines()) if user_text else 0,
        "mode_picker": mode_picker,
        "active_work": _has_active_work_context(st),
        # These are reconciliation sources, not bounded evidence previews.
        "main_objective": str(st.get("main_objective") or ""),
        "current_objective": str(st.get("current_objective") or ""),
        "objective_reconciliation": (
            "For a correction reversing instructions embedded in main_objective, return "
            "reconciled_main_objective in the conversation transition: the existing overall "
            "goal with reversed instructions removed or revised and compatible requirements "
            "retained. Use objective_update=preserve_main; never substitute the turn subtask "
            "or current step. Otherwise leave it empty. Reconcile objective wording independently "
            "of retiring active constraint IDs. A scoped authorization changes the applicable "
            "constraints of the existing outcome; it does not make recording permission the goal."
        ),
        "prior_conversation_transition": _bounded_transition_state(st),
        "active_constraints": [
            {"id": ref, "text": text} for ref, text in active_constraint_refs(st).items()
        ],
        "previous_user_message": _recent_history_message(
            st,
            role="user",
            skip_turn_id=current_turn_id,
            max_chars=2000,
        ),
        "previous_assistant_message": previous_assistant,
        "prior_turn": _prior_turn_packet(st),
        "prior_tool_evidence_digest": prior_evidence,
        "external_invocation_digest": invocation_evidence,
        "external_invocation_digest_omitted": invocation_omitted,
        "session_summary": _compact_text(st.get("_session_summary") or "", max_chars=2000),
    }
    choice = st.get("_selected_action_choice")
    if (isinstance(choice, dict) and choice.get("turn_uid") == st.get("_current_turn_uid")
            and choice.get("scope") in {"continuation", "correction", "new_goal"}):
        payload["selected_action_scope"] = choice["scope"]
        payload["selected_action_scope_instruction"] = (
            "The user explicitly selected this relationship. Honor it when classifying "
            "the request; do not substitute a different scope."
        )
    return payload


def _routing_cache_key(user_text: str, state: dict[str, Any] | None = None) -> str:
    return json.dumps(
        _build_payload(user_text, state),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _evidence_fingerprint(user_text: str, state: dict[str, Any] | None = None) -> str:
    cache_key = _routing_cache_key(user_text, state)
    return hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
