from __future__ import annotations

import json

import pytest

from tars.agentic.objective.objective_evidence_tool import verify_objective_evidence
from tars.agentic.objective.objective_result_fence import capture_batch, record_tool_evidence_and_checkpoint
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_tool import execute_objective_update
from tests.helpers import setup


def test_unfinished_child_does_not_break_read_checkpoint(live):
    state, storage, _ = live
    setup(state, storage, criterion_description="Report contains diagnostics")
    execute_objective_update({
        "expected_revision": 3, "actions": [{
            "kind": "create_node", "id": "pending-child", "parent_id": "root",
            "outcome": "Finish validation",
            "criteria": [{"id": "done", "description": "Validated"}],
        }],
    }, state, "create-child")
    batch = [("inspect", "Read", {"path": "report"})]
    capture_batch(state, batch)
    result = {"tool_call_id": "inspect", "content": "Current diagnostics"}
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[result])
    assert any(entry["call_id"] == "inspect" for entry in state["_turn_function_chain"])
    assert not result.get("acceptance_record_ids")


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_executed_shell_measurement_can_verify_criterion(
    live, tmp_path, archived, line_ending,
):
    from tars.agentic.evidence.invocation_output import archive_invocation_output

    state, storage, _ = live
    state["working_dir"] = str(tmp_path)
    args = setup(state, storage, criterion_description="Frozen evaluation lift exceeds 1.4")
    batch = [("measure", "Shell", {"command": "python evaluate_frozen.py"})]
    capture_batch(state, batch)
    result = {
        "tool_call_id": "measure",
        "content": "Exit code: 0\n\nstdout:\nLift: 1.42".replace("\n", line_ending),
    }
    if archived:
        archive_invocation_output(
            state, source_call_id="measure", output=result["content"], cwd=str(tmp_path),
        )
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[result])
    if archived:
        entry = state["_turn_function_chain"][-1]
        assert entry["full_output_chars"] == len(entry["output"])

    verified = json.loads(verify_objective_evidence(state, {
        "revision": 3, "node_id": "root", "criterion_id": "hash", "evidence_call_id": "measure",
    }))
    args["actions"][0]["acceptance_record_ids"] = [verified["acceptance_record_id"]]
    assert json.loads(verify_objective_evidence(state, {
        "revision": 3, "node_id": "root", "criterion_id": "hash", "evidence_call_id": "measure",
    })) == verified
    execute_objective_update(args, state, "complete")
    assert storage.store.load("session").nodes["root"].status == "completed"


@pytest.mark.parametrize("damage", ["missing", "tamper", "stale", "mixed"])
def test_acceptance_failures_leave_tree_unchanged(live, damage):
    state, storage, _ = live
    args = setup(state, storage)
    if damage == "missing":
        storage.acceptances.records.clear()
    elif damage == "tamper":
        key = next(iter(storage.acceptances.records))
        record = storage.acceptances.load(*key)
        storage.acceptances.records[key] = record.model_copy(
            update={"artifact_content": "forged"},
        ).model_dump_json()
    elif damage == "stale":
        execute_objective_update({"expected_revision": 3, "actions": [
            {"kind": "change_focus", "root_id": "root", "active_node_id": "root"},
        ]}, state, "change")
    else:
        args["actions"].append({"kind": "change_focus", "root_id": "root"})
    revision = storage.store.load("session").revision
    with pytest.raises((ObjectiveRuntimeError, ValueError)):
        execute_objective_update(args, state, "complete")
    assert storage.store.load("session").revision == revision
    assert storage.store.load("session").nodes["root"].status == "active"


