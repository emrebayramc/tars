"""Keep user-authored requests distinct from selected assistant proposals."""

from tars.agentic.pull_requests.delivery_records import (
    DeliveryAssessment as DeliveryAssessment,
)
from tars.agentic.pull_requests.delivery_records import (
    delivery_working_set,
)
from tars.agentic.pull_requests.delivery_records import (
    record_delivery_assessment as record_delivery_assessment,
)


def delivery_assessment_schema():
    from tars.agentic.objective.objective_tool_contract import _schema

    def strict(value):
        if isinstance(value, list):
            return [strict(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: strict(item) for key, item in value.items()}
        if result.get("type") == "object":
            result["required"] = list(result["properties"])
        return result

    return {"anyOf": [strict(_schema(DeliveryAssessment)), {"type": "null"}]}


def _assessment_summary(assessment):
    if not isinstance(assessment, dict):
        return None
    summary = {
        key: value[:320] if isinstance(value, str) else value
        for key, value in assessment.items() if key in {
            "deliverable", "status", "remaining", "current_decision",
            "next_action_effect", "recorded_at",
        }
    }
    summary.update({
        f"{key}_omitted_chars": len(value) - 320
        for key, value in assessment.items()
        if key in summary and isinstance(value, str) and len(value) > 320
    })
    impact = assessment.get("next_action_impact")
    if isinstance(impact, dict):
        decision_at_stake = str(impact.get("decision_at_stake") or "")
        summary["next_action_impact"] = {
            "root_criterion_id": str(impact.get("root_criterion_id") or ""),
            "decision_at_stake": decision_at_stake[:120],
            "decision_at_stake_omitted_chars": max(0, len(decision_at_stake) - 120),
            **{
                key: {
                    "changes_decision": branch.get("changes_decision"),
                    "decision": str(branch.get("decision") or "")[:120],
                    "decision_omitted_chars": max(
                        0, len(str(branch.get("decision") or "")) - 120,
                    ),
                }
                for key in ("if_supports", "if_not")
                if isinstance(branch := impact.get(key), dict)
            },
        }
    return summary


def _current_assessment_summary(state, assessment, root_uid):
    if (
        not isinstance(root_uid, str) or not root_uid
        or not isinstance(assessment, dict)
        or assessment.get("root_turn_uid") != root_uid
    ):
        return None
    summary = _assessment_summary(assessment)
    evidence = (state.get("_tool_evidence_by_turn") or {}).get(
        str(state.get("_current_turn_id"))
    ) or []
    count = assessment.get("evidence_count_at_record")
    newer = max(0, len(evidence) - count) if type(count) is int and count >= 0 else None
    if newer is None or newer:
        return {
            "deliverable": summary.get("deliverable", ""),
            "declared_status": summary.get("status", ""),
            "recorded_at": summary.get("recorded_at", ""),
            "newer_tool_results": newer,
            "remaining_requires_reassessment": True,
        }
    return summary


def delivery_context(state):
    from tars.agentic.pull_requests.pr_delivery_checkout import historical_checkout
    from tars.turn_steering import steering_messages

    scope = state.get("_primary_turn_scope") or {}
    root_uid = scope.get("delivery_root_turn_uid")
    history = state.get("history") or []
    current_uid = state.get("_current_turn_uid")
    users = []
    for entry in history:
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        uid = entry.get("turn_uid")
        if uid == root_uid:
            users.clear()
        if isinstance(uid, str) and isinstance(entry.get("content"), str):
            users.append(entry)
        if uid == current_uid:
            break
    seen_uids = {entry["turn_uid"] for entry in users}
    for message in steering_messages(state):
        uid = message.get("turn_uid")
        if (isinstance(uid, str) and uid not in seen_uids
                and isinstance(message.get("content"), str)):
            users.append(message)
            seen_uids.add(uid)
    direct = []
    selected = []
    root_request = None
    for entry in users:
        extras = entry.get("extras") or {}
        proposal = extras.get("selected_next_action_source")
        selected_answer = any(
            answer.get("option_ids") and answer.get("labels")
            and answer.get("text") in answer["labels"]
            for answer in extras.get("question_answers") or []
            if isinstance(answer, dict)
        )
        packet = {
            "turn_uid": entry["turn_uid"], "text": entry["content"][:800],
            "omitted_chars": max(0, len(entry["content"]) - 800),
        }
        is_proposal = proposal is not None or selected_answer
        if entry["turn_uid"] == root_uid:
            root_request = {**packet, "source_kind": "selected_proposal" if is_proposal else "user_request"}
        (selected if is_proposal else direct).append(packet)
    user_ids = {entry["turn_uid"] for entry in users}
    progress = []
    current_delivery = None
    for turn in state.get("turns") or []:
        if root_uid and turn.get("turn_uid") == root_uid and root_request is None:
            # History can be compacted independently of the turn journal.
            text = turn.get("user_text")
            if isinstance(text, str):
                from tars.agentic.primary.primary_request_provenance import user_record_source_kind

                root_request = {
                    "turn_uid": root_uid, "text": text[:800], "omitted_chars": max(0, len(text) - 800),
                    "source_kind": user_record_source_kind(turn),
                }
        if turn.get("turn_uid") not in user_ids:
            continue
        extras = turn.get("extras") or {}
        assessment = extras.get("delivery_assessment")
        if turn.get("turn_uid") == current_uid:
            current_delivery = _current_assessment_summary(state, assessment, root_uid)
            continue
        progress.append({
            "turn_uid": turn["turn_uid"],
            "declared_delivery": _assessment_summary(assessment),
            "turn_outcome": extras.get("outcome"),
            "historical_tool_availability": [{
                "tool": item["tool"], "reason": item["reason"],
                "source_turn_uid": turn["turn_uid"],
            } for item in extras.get("tool_availability") or []],
            "answer_excerpt": str(turn.get("assistant_text") or "")[:320],
        })
    context = {
        "root_source_present": root_request is not None,
        "root_request": root_request,
        "recent_direct_user_requests": [item for item in direct[-2:] if item["turn_uid"] != root_uid],
        "selected_proposal_count": len(selected),
        "recent_selected_proposals": selected[-1:],
        "recent_results": progress[-2:],
        "working_set": delivery_working_set(state),
    }
    if current_delivery is not None:
        context["current_delivery"] = current_delivery
    checkout = historical_checkout(state, state.get("_turn_working_dir") or state.get("working_dir"))
    if checkout is not None:
        context["historical_pr_checkout"] = checkout
    return context
