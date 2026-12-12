from __future__ import annotations

from pathlib import Path
from typing import Any

QUESTION_PREFIX = "tars_modularity_guard:"
OPTION_REFACTOR = "refactor"
OPTION_EXTRACT_RELEVANT = "extract_relevant"
# Kept for answers recorded by older sessions; new questions must not expose it.
OPTION_EDIT_MINIMAL = "edit_minimal"
OPTION_DEFER = "defer"
_VALID_OPTIONS = frozenset({
    OPTION_REFACTOR,
    OPTION_EXTRACT_RELEVANT,
    OPTION_EDIT_MINIMAL,
    OPTION_DEFER,
})


def modularity_guard_suppressed(state: dict[str, Any] | None) -> bool:
    """Suspend the guard while the turn works on a selected pull request."""
    from tars.agentic.pull_requests.pr_work_scope import selected_pr_work

    return selected_pr_work(state) is not None


def question_id_for_path(resolved_path: str) -> str:
    return f"{QUESTION_PREFIX}{Path(resolved_path).resolve()}"


def record_question_answers(
    state: dict[str, Any], answers: list[dict[str, Any]]
) -> dict[str, str]:
    """Persist valid structured answers to canonical large-file guard questions."""
    decisions = state.get("_modularity_guard_decisions")
    if type(decisions) is not dict:
        decisions = {}
        state["_modularity_guard_decisions"] = decisions

    for answer in answers:
        if type(answer) is not dict:
            continue
        question_id = str(answer.get("question_id") or "")
        if question_id[: len(QUESTION_PREFIX)] != QUESTION_PREFIX:
            continue
        option_ids = answer.get("option_ids")
        if type(option_ids) is not list or len(option_ids) != 1:
            continue
        option_id = str(option_ids[0] or "").strip().lower()
        if option_id not in _VALID_OPTIONS:
            continue
        raw_path = question_id[len(QUESTION_PREFIX) :]
        if not raw_path:
            continue
        canonical_id = question_id_for_path(raw_path)
        if question_id != canonical_id:
            continue
        decisions[canonical_id] = option_id
        decisions.pop(str(Path(raw_path).resolve()), None)
    return decisions


def restore_persisted_question_answers(state: dict[str, Any]) -> bool:
    """Restore canonical modularity decisions from completed turn answers once."""
    decisions = state.get("_modularity_guard_decisions")
    if type(decisions) is not dict:
        decisions = {}
        state["_modularity_guard_decisions"] = decisions

    restored = False
    for collection_key in ("history", "turns"):
        collection = state.get(collection_key)
        if not isinstance(collection, list):
            continue
        for entry in reversed(collection):
            if not isinstance(entry, dict):
                continue
            extras = entry.get("extras")
            answers = extras.get("question_answers") if isinstance(extras, dict) else None
            if not isinstance(answers, list):
                continue
            for answer in answers:
                if not isinstance(answer, dict):
                    continue
                question_id = str(answer.get("question_id") or "")
                if not question_id.startswith(QUESTION_PREFIX) or question_id in decisions:
                    continue
                record_question_answers(state, [answer])
                restored = question_id in decisions
    return restored


def decision_for_path(state: dict[str, Any] | None, resolved_path: str) -> str:
    if state is None:
        return ""
    decisions = state.get("_modularity_guard_decisions")
    if type(decisions) is not dict:
        return ""
    canonical_path = str(Path(resolved_path).resolve())
    question_id = question_id_for_path(canonical_path)
    decision = decisions.get(question_id)
    if decision in _VALID_OPTIONS:
        return decision
    legacy_decision = decisions.get(canonical_path)
    if legacy_decision in _VALID_OPTIONS:
        decisions[question_id] = legacy_decision
        decisions.pop(canonical_path, None)
        return legacy_decision
    return ""


def authorize_extract_relevant(state: dict[str, Any] | None, resolved_path: str) -> None:
    """Record the guard's automatic extraction policy for an oversized source file."""
    if state is None:
        return
    decisions = state.setdefault("_modularity_guard_decisions", {})
    if type(decisions) is dict:
        decisions[question_id_for_path(resolved_path)] = OPTION_EXTRACT_RELEVANT
def clear_decision(state: dict[str, Any] | None, resolved_path: str) -> None:
    if state is None:
        return
    decisions = state.get("_modularity_guard_decisions")
    if type(decisions) is dict:
        canonical_path = str(Path(resolved_path).resolve())
        decisions.pop(question_id_for_path(canonical_path), None)
        decisions.pop(canonical_path, None)


__all__ = [
    "OPTION_DEFER",
    "OPTION_EDIT_MINIMAL",
    "OPTION_EXTRACT_RELEVANT",
    "OPTION_REFACTOR",
    "authorize_extract_relevant",
    "clear_decision",
    "decision_for_path",
    "modularity_guard_suppressed",
    "question_id_for_path",
    "record_question_answers",
    "restore_persisted_question_answers",
]
