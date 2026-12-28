"""Keep rejected observation requirements intact during terminal citation repair."""
from tars.runtime_context import turn_scratch


def begin_citation_repair(state, decision, error):
    from tars.agentic.objective.objective_storage import storage_for_state
    from tars.agentic.primary.primary_work_completion import rejected_completion_citations

    work = decision.work_selection
    if not work or not work.completions:
        return []
    if "active_at_rejection" in error.details:
        active = error.details["active_at_rejection"]
    else:
        storage = storage_for_state(state)
        active = (
            storage.runtime(state.get("session_id") or state.get("id")).resume().active_node_id
            if storage else None
        )
    failures = rejected_completion_citations(state, work, active)
    if not failures:
        return []
    turn_scratch(state)["_completion_citation_repair"] = {
        "status": decision.status,
        "can_resume": decision.execution_scope == "goal" and error.details.get("issue") == "failed_execution",
        "failures": failures, "active": active, "revision": work.expected_revision,
    }
    return failures


def _criterion_kinds(repair, failure, decision):
    work = decision.work_selection
    return {
        obs.evidence_kind
        for completion in work.completions for obs in completion.observations
        if (completion.node_id or repair["active"]) == failure["node"]
        and obs.criterion_id == failure["criterion"]
    } if work else set()


def require_supported_repair(state, decision):
    from tars.agentic.objective.objective_work_view import ObjectiveContractError
    from tars.agentic.primary.primary_auto_completion import answer_only_turn, stopped_change

    repair = turn_scratch(state).get("_completion_citation_repair")
    if not repair:
        return
    # A failed run proves no work, but reporting it can be all the user asked for,
    # alone or after a change the user told TARS to leave as it is.
    reported_run = repair["status"] == "completed" and (
        decision.execution_scope == "answer" and answer_only_turn(decision, state)
        or stopped_change(decision, state)
    )
    work = decision.work_selection
    if work and work.expected_revision != repair["revision"] and any(c.node_id is None for c in work.completions):
        raise ObjectiveContractError("invalid_acceptance", "use explicit completion node IDs after a revision change")
    if decision.status == "working" and repair["status"] != "working" and not repair.get("can_resume"):
        raise ObjectiveContractError("invalid_acceptance", "citation repair requires a final decision")
    for failure in repair["failures"]:
        kinds = _criterion_kinds(repair, failure, decision)
        if kinds == {"observation"} or not kinds and (
            failure["issue"] == "unknown_call"
            or failure["issue"] == "failed_execution" and reported_run
            or decision.status in {"blocked", "working", "needs_input"}
        ):
            continue
        raise ObjectiveContractError(
            "invalid_acceptance", "rebind observation evidence or omit the unsupported completion",
            issue="unsupported_citation_repair", node_id=failure["node"], criterion_id=failure["criterion"],
        )


def read_repair_qualification(state, decision):
    repair = turn_scratch(state).get("_completion_citation_repair")
    if not repair or decision is None or decision.status != "blocked":
        return ""
    return "\n".join(dict.fromkeys(
        f"Unverified: the earlier read of {f.get('read_path') or f['source_call_id']} "
        f"does not establish criterion {f['criterion']}."
        for f in repair["failures"] if f["issue"] == "stale_read" and not _criterion_kinds(repair, f, decision)
    ))
