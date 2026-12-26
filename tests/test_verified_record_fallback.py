import json
from types import SimpleNamespace

import pytest

from tars.agentic.context import response_chain_input as rci
from tars.agentic.objective.objective_work_view import ObjectiveContractError
from tars.agentic.primary import primary_auto_completion as ac
from tars.agentic.primary import primary_terminal_contract as tc


def _refusal(issue):
    return ObjectiveContractError("invalid_acceptance", "refused", issue=issue)


def _decision():
    return SimpleNamespace(work_selection="hand-written", delivery_assessment="model's")


def _commits(monkeypatch, outcomes):
    """Each commit attempt pops the next outcome: an error to raise, or None."""
    seen = []

    def commit(decision, state):
        seen.append(decision.work_selection)
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(tc, "_commit_terminal_contract", commit)
    return seen


def _fill(monkeypatch, result):
    def fill(decision, state):
        if result:
            decision.work_selection, decision.delivery_assessment = "verified", "delivered"
        return result

    monkeypatch.setattr(ac, "fill_delivered_completion", fill)


@pytest.mark.parametrize("issue", ["ineligible_observation", "unfinished_authorized_work"])
def test_a_refused_record_is_replaced_by_the_verified_one(monkeypatch, issue):
    seen = _commits(monkeypatch, [_refusal(issue), None])
    _fill(monkeypatch, True)
    decision = _decision()
    tc.commit_terminal_contract(decision, {})
    assert seen == ["hand-written", "verified"]
    assert decision.work_selection == "verified"


def test_other_refusals_go_back_to_the_model(monkeypatch):
    _commits(monkeypatch, [_refusal("unselected_user_choice")])
    _fill(monkeypatch, True)
    decision = _decision()
    with pytest.raises(ObjectiveContractError):
        tc.commit_terminal_contract(decision, {})
    assert decision.work_selection == "hand-written"


def test_an_unverifiable_delivery_keeps_the_models_record_and_refusal(monkeypatch):
    refusal = _refusal("ineligible_observation")
    _commits(monkeypatch, [refusal])
    _fill(monkeypatch, False)
    decision = _decision()
    with pytest.raises(ObjectiveContractError) as raised:
        tc.commit_terminal_contract(decision, {})
    assert raised.value is refusal
    assert (decision.work_selection, decision.delivery_assessment) == ("hand-written", "model's")


def test_if_the_verified_record_is_refused_too_the_first_refusal_stands(monkeypatch):
    refusal = _refusal("stale_read")
    _commits(monkeypatch, [refusal, _refusal("missing_root_completion")])
    _fill(monkeypatch, True)
    decision = _decision()
    with pytest.raises(ObjectiveContractError) as raised:
        tc.commit_terminal_contract(decision, {})
    assert raised.value is refusal
    assert (decision.work_selection, decision.delivery_assessment) == ("hand-written", "model's")


def test_a_missing_record_is_not_retried(monkeypatch):
    # With no hand-written record, the verified one was already tried on the first pass.
    seen = _commits(monkeypatch, [_refusal("unfinished_authorized_work")])
    _fill(monkeypatch, True)
    decision = SimpleNamespace(work_selection=None, delivery_assessment=None)
    with pytest.raises(ObjectiveContractError):
        tc.commit_terminal_contract(decision, {})
    assert seen == [None]


@pytest.mark.parametrize("entry, failed", [
    ({"output": "ERROR: old_str not found in a.py"}, True),
    ({"output": "BLOCKED: approval declined"}, True),
    ({"output": "TIMEOUT: after 120s"}, True),
    ({"output": "done", "is_error": True}, True),
    ({"output": "done", "execution_status": "not_executed"}, True),
    ({"output": "Wrote a.py"}, False),
    ({"output": "exit 1\nFAILED test_a"}, False),  # a failing check is still an observation
])
def test_failed_results_are_recognised(entry, failed):
    assert rci._failed_result(entry) is failed


def test_a_failed_result_is_labelled_so_it_is_not_cited(monkeypatch):
    monkeypatch.setattr("tars.agentic.primary.primary_turn_scope.primary_scope_for_state", lambda s: {})
    monkeypatch.setattr(rci, "execution_provenance", lambda state, call_id: {})
    state = {"_turn_function_chain": [
        {"call_id": "c1", "name": "MultiFileBulkStrReplace", "output": "ERROR: old_str not found"},
        {"call_id": "c2", "name": "MultiFileBulkStrReplace", "output": "Edited a.py"},
    ]}
    items = [{"type": "function_call_output", "call_id": c, "output": "x"} for c in ("c1", "c2")]
    receipts = [json.loads(item["output"].split("\n", 1)[0])
                for item in rci._with_tool_result_provenance(items, state)]
    assert "ineligible_ref" in receipts[0] and "evidence_ref" not in receipts[0]
    assert "evidence_ref" in receipts[1] and "ineligible_ref" not in receipts[1]


def test_planning_description_names_only_tools_the_runtime_runs_with_a_plan():
    import re

    from tars.agentic.objective.objective_batch import _LOCAL_READ_TOOLS, _WORKSPACE_EDIT_TOOLS
    from tars.agentic.primary import primary_tool_schema

    source = re.sub(r'"\s*\n\s*"', "", open(primary_tool_schema.__file__).read())
    named = re.search(r"same response: ([^.]*?) sent with a plan update run under it", source).group(1)
    names = {name.strip() for name in re.split(r",| and ", named) if name.strip()}
    assert names and names <= _LOCAL_READ_TOOLS | _WORKSPACE_EDIT_TOOLS
