from types import SimpleNamespace

from tars.agentic.evidence.tool_evidence_ref import tool_evidence_ref
from tars.agentic.primary import primary_auto_completion as ac


def _shell(call_id, code=0):
    return {"turn_id": 1, "call_id": call_id, "name": "Shell", "output": f"exit {code}"}


def _edit(call_id):
    return {"turn_id": 1, "call_id": call_id, "name": "Write", "mutation_paths": ["a.py"]}


def _state(chain, monkeypatch):
    monkeypatch.setattr(
        "tars.agentic.objective.objective_evidence_tool._successful_shell_status",
        lambda state, entry: entry["output"] == "exit 0",
    )
    monkeypatch.setattr(
        ac, "_citable_call_ids",
        lambda state, ids: {i for i in ids if not str(i).startswith("bad")},
    )
    return {"_current_turn_id": 1, "_turn_function_chain": chain}


def test_refs_need_an_edit_and_a_passing_check_after_it(monkeypatch):
    state = _state([_edit("w1"), _shell("s1")], monkeypatch)
    assert ac._verified_change_refs(state) == [tool_evidence_ref("w1"), tool_evidence_ref("s1")]


def test_no_refs_when_the_check_after_the_last_edit_failed(monkeypatch):
    state = _state([_edit("w1"), _shell("s1"), _edit("w2"), _shell("s2", code=1)], monkeypatch)
    assert ac._verified_change_refs(state) == []


def test_no_refs_without_an_edit(monkeypatch):
    assert ac._verified_change_refs(_state([_shell("s1")], monkeypatch)) == []


def test_no_refs_from_an_earlier_turn(monkeypatch):
    old = dict(_edit("w0"), turn_id=0)
    assert ac._verified_change_refs(_state([old, _shell("s1")], monkeypatch)) == []


def test_unfinished_or_offered_work_is_left_to_the_model():
    base = dict(status="completed", execution_scope="goal", next_action_kind="none",
                follow_up_requested=False, work_selection=None, constraint_selection=None,
                review_scope_action="none", blocker_call_id="", no_next_action_reason="",
                delivery_assessment=None)
    for change in ({"status": "blocked"}, {"next_action_kind": "execute"},
                   {"execution_scope": "step"}, {"follow_up_requested": True},
                   {"no_next_action_reason": "waiting on CI"}):
        assert ac.fill_delivered_completion(SimpleNamespace(**{**base, **change}), {}) is False


def test_a_failed_edit_attempt_is_not_cited(monkeypatch):
    state = _state([_edit("bad1"), _edit("w2"), _shell("s1")], monkeypatch)
    assert ac._verified_change_refs(state) == [tool_evidence_ref("w2"), tool_evidence_ref("s1")]


def test_no_refs_when_no_edit_is_citable(monkeypatch):
    assert ac._verified_change_refs(_state([_edit("bad1"), _shell("s1")], monkeypatch)) == []
