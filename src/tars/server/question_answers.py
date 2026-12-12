from __future__ import annotations

import datetime as dt
import json
from typing import Any

from tars.agentic.usage.execution_budget import filter_legacy_execution_budget_questions
from tars.modularity_guard import record_question_answers
from tars.server.turn_journal import finalize_turn


def _pending_question_context(
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], int | None]:
    pending = state.get("_pending_questions")
    turn_id = state.get("_pending_question_turn_id")
    pending = filter_legacy_execution_budget_questions(pending)
    if pending:
        return pending, turn_id if isinstance(turn_id, int) else None

    for message in reversed(state.get("history") or []):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        extras = message.get("extras")
        questions = extras.get("questions") if isinstance(extras, dict) else None
        questions = filter_legacy_execution_budget_questions(questions)
        if questions and not extras.get("question_answers"):
            message_turn_id = message.get("turn_id")
            return questions, message_turn_id if isinstance(message_turn_id, int) else None
    return [], None


def parse_submitted_question_answers(raw_answers: str) -> list[dict[str, Any]] | None:
    """Decode the optional structured card payload before resolving active questions."""
    if not raw_answers.strip():
        return None
    try:
        decoded = json.loads(raw_answers)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "The question answer payload is invalid. Please answer the active question again."
        ) from exc
    if not isinstance(decoded, list) or not all(isinstance(answer, dict) for answer in decoded):
        raise ValueError(
            "The question answer payload is invalid. Please answer the active question again."
        )
    return decoded


def _question_index(questions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for question in questions:
        if not isinstance(question, dict):
            raise ValueError("The pending question state is invalid.")
        question_id = str(question.get("id") or "").strip()
        if not question_id or question_id in indexed:
            raise ValueError("The pending question state has invalid question IDs.")
        indexed[question_id] = question
    return indexed


def _resolved_answer(
    question: dict[str, Any],
    *,
    option_ids: list[Any],
    labels: list[Any],
    free_text: str,
    requested_scope: Any = None,
) -> dict[str, Any]:
    requested_ids = [
        str(value).strip() for value in option_ids if value is not None and str(value).strip()
    ]
    requested_labels = [
        str(value).strip() for value in labels if value is not None and str(value).strip()
    ]
    options = [option for option in question.get("options") or [] if isinstance(option, dict)]

    selected: list[dict[str, Any]] = []
    if requested_ids:
        by_id = {str(option.get("id") or "").strip(): option for option in options}
        if len(set(requested_ids)) != len(requested_ids) or any(
            option_id not in by_id for option_id in requested_ids
        ):
            raise ValueError("The selected option does not match the active question card.")
        selected = [by_id[option_id] for option_id in requested_ids]
        if requested_labels:
            selected_labels = [str(option.get("label") or "").strip() for option in selected]
            if selected_labels != requested_labels:
                raise ValueError(
                    "The selected option labels do not match the active question card."
                )
    elif requested_labels:
        by_label = {
            str(option.get("label") or "").strip().casefold(): option for option in options
        }
        folded_labels = [label.casefold() for label in requested_labels]
        if len(set(folded_labels)) != len(folded_labels) or any(
            label not in by_label for label in folded_labels
        ):
            raise ValueError("The selected option does not match the active question card.")
        selected = [by_label[label] for label in folded_labels]

    if selected and free_text:
        raise ValueError("Submit either selected options or free text, not both.")
    if not selected and not free_text:
        raise ValueError("The pending question requires an answer.")
    if len(selected) > 1 and not bool(question.get("allow_multiple")):
        raise ValueError("This question accepts only one option.")
    offered_scope = selected[0].get("scope") if len(selected) == 1 else None
    if requested_scope is not None and requested_scope != offered_scope:
        raise ValueError("The selected scope does not match the active question card.")

    selected_ids = [str(option.get("id") or "").strip() for option in selected]
    selected_labels = [str(option.get("label") or "").strip() for option in selected]
    result = {
        "question_id": str(question.get("id") or "").strip(),
        "prompt": str(question.get("prompt") or "").strip(),
        "option_ids": selected_ids,
        "labels": selected_labels,
        "text": free_text or "\n".join(selected_labels),
    }
    if requested_scope is not None and offered_scope in {
        "continuation", "correction", "new_goal",
    }:
        result["scope"] = offered_scope
    return result


def _free_text_answer(question: dict[str, Any], text: str) -> dict[str, Any]:
    matched = next(
        (
            option
            for option in question.get("options") or []
            if isinstance(option, dict)
            and text.casefold()
            in {
                str(option.get("id") or "").strip().casefold(),
                str(option.get("label") or "").strip().casefold(),
            }
        ),
        None,
    )
    return _resolved_answer(
        question,
        option_ids=[matched.get("id")] if matched is not None else [],
        labels=[matched.get("label")] if matched is not None else [],
        free_text="" if matched is not None else text,
    )


def resolve_pending_question_answers(
    state: dict[str, Any],
    submitted_answers: list[dict[str, Any]] | None,
    fallback_text: str,
) -> list[dict[str, Any]]:
    pending, _ = _pending_question_context(state)
    if not pending:
        if submitted_answers:
            raise ValueError("No pending question is available for this answer.")
        return []

    questions_by_id = _question_index(pending)
    if submitted_answers is None:
        text = fallback_text.strip()
        if not text:
            raise ValueError("The pending question requires an answer.")
        return [_free_text_answer(question, text) for question in pending]

    if not isinstance(submitted_answers, list) or not submitted_answers:
        raise ValueError("The structured question answer payload is invalid.")

    resolved: list[dict[str, Any]] = []
    answered_ids: set[str] = set()
    for answer in submitted_answers:
        if not isinstance(answer, dict):
            raise ValueError("The structured question answer payload is invalid.")
        question_id = str(answer.get("question_id") or "").strip()
        question = questions_by_id.get(question_id)
        if question is None or question_id in answered_ids:
            raise ValueError("The answer does not match the active question card.")
        option_ids = answer.get("option_ids") or []
        labels = answer.get("labels") or []
        if not isinstance(option_ids, list) or not isinstance(labels, list):
            raise ValueError("The structured question answer payload is invalid.")
        answered_ids.add(question_id)
        resolved.append(
            _resolved_answer(
                question,
                option_ids=option_ids,
                labels=labels,
                free_text=str(answer.get("text") or "").strip(),
                requested_scope=answer.get("scope"),
            )
        )

    if answered_ids != set(questions_by_id):
        raise ValueError("Answer every pending question before continuing.")
    return resolved


def commit_question_resolution(
    state: dict[str, Any],
    answers: list[dict[str, Any]],
    updated_at: str | None = None,
) -> None:
    pending, turn_id = _pending_question_context(state)
    if not pending:
        raise ValueError("No pending question is available for this answer.")
    pending_ids = set(_question_index(pending))
    answer_ids = {
        str(answer.get("question_id") or "").strip()
        for answer in answers
        if isinstance(answer, dict)
    }
    if not answers or answer_ids != pending_ids or len(answer_ids) != len(answers):
        raise ValueError("The answer does not match the active question card.")
    resolved_at = updated_at or dt.datetime.now(dt.UTC).isoformat()
    turn_extras: dict[str, Any] = {}
    assistant_text = ""
    if isinstance(turn_id, int):
        for message in reversed(state.get("history") or []):
            if not isinstance(message, dict):
                continue
            if message.get("role") != "assistant" or message.get("turn_id") != turn_id:
                continue
            turn_extras = dict(message.get("extras") or {})
            turn_extras["question_answers"] = answers
            message["extras"] = turn_extras
            assistant_text = str(message.get("content") or "")
            break
        finalize_turn(
            state,
            turn_id=turn_id,
            status="completed",
            updated_at=resolved_at,
            assistant_text=assistant_text,
            extras=turn_extras or None,
        )

    state["_resolved_question_answers"] = answers
    record_question_answers(state, answers)
    state["_last_question_answers"] = answers
    first = answers[0]
    first_option_ids = first.get("option_ids") or []
    if first_option_ids:
        state["_last_question_answer"] = {
            "question_id": first.get("question_id"),
            "option_id": first_option_ids[0],
        }
    else:
        state.pop("_last_question_answer", None)
    state.pop("_pending_questions", None)
    state.pop("_pending_questions_preamble", None)
    state.pop("_pending_question_turn_id", None)


def format_question_answer_context(answers: list[dict[str, Any]]) -> str:
    grouped: list[tuple[str, list[str]]] = []
    for answer in answers:
        prompt = str(answer.get("prompt") or "").strip()
        text = str(answer.get("text") or "").strip()
        if grouped and grouped[-1][0] == text:
            grouped[-1][1].append(prompt)
            continue
        grouped.append((text, [prompt]))
    blocks = []
    for text, prompts in grouped:
        questions = "\n".join(f"Question: {prompt}" for prompt in prompts)
        blocks.append(f"{questions}\nResolved answer: {text}")
    return (
        "[RESOLVED ASKQUESTION ANSWERS — continue the paused work with these answers; "
        "do not ask the same question again.]\n" + "\n\n".join(blocks)
    )
