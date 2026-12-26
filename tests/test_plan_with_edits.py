"""File edits written in the same response as a plan update run under that plan."""
import pytest

from tars.agentic.objective import objective_batch as ob

_PLAN = [("p1", "UpdateObjectiveTree", {"actions": [{"kind": "revise_node", "node_id": "n"}]})]
_RESTRICT = [("p1", "UpdateObjectiveTree", {"actions": [{"kind": "set_user_constraints"}]})]


def _tools(*names):
    return [(f"c{i}", name, {}) for i, name in enumerate(names)]


@pytest.mark.parametrize("names", [
    ("Read",), ("Read", "Grep"), ("Write",), ("Read", "Write", "MultiFileBulkStrReplace"),
])
def test_reads_and_file_edits_run_under_the_new_plan(names):
    assert ob._runs_under_committed_plan(_tools(*names), _PLAN, {})


@pytest.mark.parametrize("names", [
    ("Shell",), ("Write", "Shell"), ("Delete",), ("Write", "NewPrDelivery"), ("Read", "Edit?"),
])
def test_other_tools_still_wait_for_the_next_step(names):
    assert not ob._runs_under_committed_plan(_tools(*names), _PLAN, {})


def test_edits_run_with_a_plan_update_that_records_restrictions():
    assert ob._runs_under_committed_plan(_tools("Write"), _RESTRICT, {})


def test_a_review_only_observes():
    assert not ob._runs_under_committed_plan(_tools("Write"), _PLAN, {"_review_task": True})
