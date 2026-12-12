from __future__ import annotations

import json

from tars.agentic.context.replay_evidence import _record_current_tool_evidence_and_checkpoint
from tars.agentic.pull_requests.pr_review_execution import (
    format_pr_review_execution_packet,
    pr_review_tool_block,
    record_pr_review_evidence,
)
from tars.agentic.pull_requests.pr_review_profile import (
    end_review_scope,
    initialize_pr_review_execution,
    terminal_review_snapshot_batch,
)


def _entry(call_id: str, name: str, args: dict, output: str) -> dict:
    return {
        "call_id": call_id,
        "name": name,
        "arguments_json": json.dumps(args),
        "output": output,
    }


def _state() -> dict:
    return {
        "_current_turn_id": 9,
        "_current_user_text": "review the pr",
        "_mode": "investigate",
        "history": [
            {
                "role": "assistant",
                "content": "Created [PR #2589](https://github.com/acme/widgets/pull/2589) "
                "against master.",
            },
            {"role": "user", "content": "review the pr"},
        ],
    }


def test_review_skill_does_not_block_explicit_execution_stage(tmp_path) -> None:
    state = {**_state(), "_mode": "execute"}
    end_review_scope(state)
    record_pr_review_evidence(state, cwd=str(tmp_path), entries=[
        _entry("skill", "ReadSkill", {"name": "pr_review"},
               '<skill name="pr_review">Review</skill>'),
    ])
    assert state.get("_review_task") is not True
    assert "_pr_review_execution" not in state


def test_review_can_follow_more_than_two_relevant_candidates(tmp_path) -> None:
    state = {**_state(), "_review_task": True}
    initialize_pr_review_execution(state, user_text="review the pr", reference="2589")
    snapshot_call_id = state["_pending_batch"][0][0]
    record_pr_review_evidence(state, cwd=str(tmp_path), entries=[
        _entry(snapshot_call_id, "GetPullRequestSnapshot", {"pr": "2589"}, json.dumps({
            "headRefOid": "abc123", "filesComplete": True, "files": [],
        })),
    ])
    for index in range(3):
        assert pr_review_tool_block(
            state, tc_id=f"candidate-{index}", fn_name="Grep",
            fn_args={"path": "src", "pattern": f"candidate-{index}"}, cwd=str(tmp_path),
        ) == ""
    assert len(state["_pr_review_execution"]["candidate_discovery_call_ids"]) == 3


def test_rejected_snapshot_dispatch_reports_blocker_instead_of_waiting(tmp_path) -> None:
    state = _state()
    state.update({"_review_task": True, "working_dir": str(tmp_path)})
    initialize_pr_review_execution(state, user_text="review the pr", reference="2589")
    batch = state["_pending_batch"]
    call_id = batch[0][0]
    _record_current_tool_evidence_and_checkpoint(
        state, iteration=1, batch=batch,
        tool_results=[{"tool_call_id": call_id, "content": "BLOCKED: no tool executor"}],
        nonexecuted_ids=frozenset({call_id}),
    )

    assert state["_pr_review_execution"]["snapshot_failed"] == {
        "call_id": call_id, "not_executed": True,
    }
    assert state["_pr_review_execution"]["snapshot_pending"] is None
    assert "blocked before execution" in format_pr_review_execution_packet(state)
    assert terminal_review_snapshot_batch(state) is None


def test_unexecuted_snapshot_output_cannot_satisfy_review(tmp_path) -> None:
    state = _state()
    state["_review_task"] = True
    initialize_pr_review_execution(state, user_text="review the pr", reference="2589")
    call_id, name, args = state["_pending_batch"][0]
    snapshot = _entry(call_id, name, args,
                      json.dumps({"headRefOid": "abc123", "filesComplete": True, "files": []}))
    snapshot["execution_status"] = "not_executed"
    record_pr_review_evidence(state, cwd=str(tmp_path), entries=[snapshot])
    assert state["_pr_review_execution"]["snapshot"] is None
    assert state["_pr_review_execution"]["snapshot_failed"]["not_executed"] is True

