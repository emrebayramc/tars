"""Bounded, recorded context for authorizing successor objectives."""
from __future__ import annotations


def _prior_history(state, turn_id):
    history = state.get("history") or []
    positions = [
        index for index, entry in enumerate(history)
        if isinstance(entry, dict) and entry.get("role") == "user"
        and entry.get("turn_uid") == turn_id
    ]
    if len(positions) != 1:
        return [], None
    index = positions[0]
    return history[:index], history[index]


def selected_question_option(state, item):
    preceding, current = _prior_history(state, item.source.turn_id)
    if current is None or current.get("content") != item.user_text:
        return None
    extras = current.get("extras")
    answers = extras.get("question_answers") if isinstance(extras, dict) else None
    if not isinstance(answers, list) or len(answers) != 1:
        return None
    answer = answers[0]
    if not isinstance(answer, dict) or answer.get("text") != item.user_text:
        return None
    option_ids, labels = answer.get("option_ids"), answer.get("labels")
    if (not isinstance(option_ids, list) or len(option_ids) != 1
            or not isinstance(labels, list) or len(labels) != 1
            or labels[0] != item.user_text):
        return None
    prior_assistant = next((
        entry for entry in reversed(preceding)
        if isinstance(entry, dict) and entry.get("role") == "assistant"
    ), None)
    if (prior_assistant is None
            or not isinstance(prior_assistant.get("turn_uid"), str)
            or not prior_assistant["turn_uid"]):
        return None
    assistant_extras = prior_assistant.get("extras")
    questions = assistant_extras.get("questions") if isinstance(assistant_extras, dict) else None
    if not isinstance(questions, list):
        return None
    for question in questions:
        if (not isinstance(question, dict)
                or question.get("id") != answer.get("question_id")
                or question.get("prompt") != answer.get("prompt")):
            continue
        for option in question.get("options") or []:
            if (isinstance(option, dict) and option.get("id") == option_ids[0]
                    and option.get("label") == labels[0]):
                return {
                    "source_turn_uid": prior_assistant.get("turn_uid"),
                    "question_id": question["id"], "option_id": option_ids[0],
                    "label": labels[0],
                    "scope": option.get("scope") if answer.get("scope") == option.get("scope")
                    and option.get("scope") in {
                        "continuation", "correction", "new_goal",
                    } else None,
                }
    return None
