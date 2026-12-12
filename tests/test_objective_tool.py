from __future__ import annotations

import json

import pytest

from tars.agentic.objective.objective_checkpoint import PendingObjectiveOperation
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    Source,
)
from tars.agentic.objective.objective_tool import (
    execute_objective_update,
)
from tars.agentic.tools.tool_batch_entry import execute_tool_batch as _execute_tool_batch
from tars.agentic.tools.tool_runtime import _execute_single_tool
from tests.helpers import focus


def test_single_dispatch_atomic_creation_and_idempotence(live):
    state, storage, blob = live
    args = {
        "expected_revision": 2,
        "actions": [
            {
                "kind": "create_node",
                "id": "child",
                "parent_id": "root",
                "outcome": "measure lift",
                "criteria": [{"id": "done", "description": "measurement recorded"}],
            },
            {"kind": "change_focus", "root_id": "root", "active_node_id": "child"},
            {"kind": "select_checklist", "root_id": "root", "node_ids": ["child"]},
        ],
    }
    blob.events.clear()
    result = _execute_single_tool("call", "UpdateObjectiveTree", args, ".", state)
    assert json.loads(result["content"])["revision"] == 3
    assert blob.events == ["prepared", "attempting", "tree_commit", "settled"]
    tree = storage.store.load("session")
    assert tree.active_node_id == "child"
    assert tree.nodes["child"].source == Source(turn_id="turn", call_id="call")
    assert tree.checklist_selections["root"].revision == 3
    assert state["tasks"] == [{"id": "legacy"}]
    assert (
        _execute_single_tool("call", "UpdateObjectiveTree", args, ".", state)["content"]
        == result["content"]
    )
    changed = {**args, "expected_revision": 3}
    assert _execute_single_tool("call", "UpdateObjectiveTree", changed, ".", state)[
        "content"
    ].startswith("ERROR:")
    assert storage.store.load("session").revision == 3


def test_delivery_sha_refresh_requires_current_branch_and_upstream(live):
    from tars.agentic.objective.objective_delivery_criteria import _HEAD_CHECK

    state, storage, _ = live
    old_sha, new_sha = "a" * 40, "b" * 40
    execute_objective_update({
        "expected_revision": 2,
        "actions": [{
            "kind": "create_node", "id": "delivery", "parent_id": "root",
            "outcome": "Verify delivery", "criteria": [{
                "id": "head", "description": (
                    "The current branch and upstream both point to the delivered commit "
                    f"{old_sha}."
                ),
            }],
        }, {"kind": "change_focus", "root_id": "root", "active_node_id": "delivery"}],
    }, state, "create-delivery")
    execute_objective_update({
        "expected_revision": 3,
        "actions": [{
            "kind": "transition_node", "node_id": "delivery", "status": "blocked",
            "reason": "Delivered SHA no longer matches the branch",
        }],
    }, state, "block-delivery")
    from tars.agentic.objective.objective_admission import require_objective_execution
    from tars.agentic.objective.objective_result_fence import objective_step_block

    head_call = ("head-check", "Shell", {"command": _HEAD_CHECK})
    other_call = ("other-check", "Shell", {"command": "pwd"})
    assert objective_step_block(state, [head_call]) is None
    assert objective_step_block(state, [other_call]).startswith("BLOCKED:")
    require_objective_execution(state, tool_names=("Shell",), tool_calls=[head_call])
    with pytest.raises(ObjectiveRuntimeError, match="select executable objective work"):
        require_objective_execution(state, tool_names=("Shell",), tool_calls=[other_call])
    state["_current_turn_id"] = 1
    state["_turn_function_chain"] = [{
        "turn_id": 1, "call_id": "head-check", "name": "Shell",
        "arguments_json": json.dumps({"command": "echo unverified"}),
        "output": (f"feature/delivery\n{new_sha}\norigin/feature/delivery\n"
                   f"{new_sha}\n{new_sha}\trefs/heads/feature/delivery\n"),
    }]
    action = {
        "kind": "refresh_delivery_sha", "node_id": "delivery", "criterion_id": "head",
        "old_sha": old_sha, "new_sha": new_sha, "evidence_call_id": "head-check",
    }
    with pytest.raises(ObjectiveRuntimeError, match="branch and upstream do not match"):
        execute_objective_update({"expected_revision": 4, "actions": [action]}, state, "echo")
    state["_turn_function_chain"][0]["arguments_json"] = json.dumps({
        "command": _HEAD_CHECK,
    })
    state["_turn_function_chain"][0]["output"] = (
        f"feature/delivery\n{new_sha}\norigin/feature/delivery\n"
        f"{new_sha}\n{old_sha}\trefs/heads/feature/delivery\n"
    )
    with pytest.raises(ObjectiveRuntimeError, match="branch and upstream do not match"):
        execute_objective_update({"expected_revision": 4, "actions": [action]}, state, "stale-remote")
    state["_turn_function_chain"][0]["output"] = (
        f"feature/delivery\n{new_sha}\norigin/feature/delivery\n"
        f"{new_sha}\n{new_sha}\trefs/heads/feature/delivery\n"
    )
    state["history"].append({"role": "user", "turn_uid": "prior", "content": old_sha})
    with pytest.raises(ObjectiveRuntimeError, match="user-pinned delivery SHA"):
        execute_objective_update({"expected_revision": 4, "actions": [action]}, state, "pinned")
    state["history"].pop()
    assert json.loads(execute_objective_update({
        "expected_revision": 4, "actions": [action],
    }, state, "refresh"))["revision"] == 5
    tree = storage.store.load("session")
    assert tree.nodes["delivery"].criteria[0].description.endswith(f"{new_sha}.")
    assert tree.nodes["delivery"].constraints == []
    assert tree.nodes["delivery"].status == "blocked"
    assert json.loads(execute_objective_update({
        "expected_revision": 4, "actions": [action],
    }, state, "refresh"))["revision"] == 5
    with pytest.raises(ObjectiveRuntimeError, match="delivery refresh call changed"):
        execute_objective_update({
            "expected_revision": 4, "actions": [{**action, "old_sha": "c" * 40}],
        }, state, "refresh")
    assert json.loads(execute_objective_update({
        "expected_revision": 5, "actions": [{
            "kind": "transition_node", "node_id": "delivery", "status": "pending",
            "reason": "Live branch and remote agree on the refreshed SHA",
        }],
    }, state, "unblock-delivery"))["revision"] == 6
    assert json.loads(execute_objective_update({
        "expected_revision": 6,
        "actions": [{"kind": "change_focus", "root_id": "root", "active_node_id": "delivery"}],
    }, state, "resume-delivery"))["revision"] == 7


def test_prepared_call_recovery_and_missing_origin_fail_closed(live):
    from tars.server.objective_recovery import resume_objective_session

    state, storage, blob = live
    blob.fail_phase = "attempting"
    assert _execute_single_tool("call", "UpdateObjectiveTree", focus(2, "root"), ".", state)[
        "content"
    ].startswith("ERROR:")
    checkpoint = storage.checkpoints.load("session")
    origin = checkpoint.pending.tool_call
    storage.checkpoints.write(
        PendingObjectiveOperation(operation=checkpoint.pending.operation, phase="prepared"),
        checkpoint.token,
    )
    with pytest.raises(Exception, match="originating tool call"):
        resume_objective_session(state)
    current = storage.checkpoints.load("session")
    storage.checkpoints.write(
        current.pending.model_copy(update={"tool_call": origin}), current.token
    )
    blob.fail_phase = None
    resume_objective_session(state)
    assert storage.store.load("session").revision == 3


def test_schema_only_advertised_with_storage_and_not_review(live, monkeypatch):
    from tars.agentic.tools.tool_schema import _tools_for_state

    state, _, _ = live
    monkeypatch.setenv("TARS_TOOL_SCHEMA_PROFILE", "full")

    def names(value):
        return {tool["name"] for tool in _tools_for_state(value)}

    assert "UpdateObjectiveTree" in names(state)
    assert "VerifyObjectiveEvidence" in names(state)
    assert "TodoWrite" not in names(state)
    assert "TodoWrite" in names({"_objective_storage_provider": lambda: None})
    assert "UpdateObjectiveTree" not in names({"_objective_storage_provider": lambda: None})
    assert "VerifyObjectiveEvidence" not in names({"_objective_storage_provider": lambda: None})
    assert "UpdateObjectiveTree" not in names({**state, "_review_task": True})
    assert "VerifyObjectiveEvidence" not in names({**state, "_review_task": True})
    assert "UpdateObjectiveTree" not in names({**state, "chat_mode": "plan"})
    assert "VerifyObjectiveEvidence" not in names({**state, "chat_mode": "plan"})
    for remote in (False, True):
        state["_remote_execution_required"] = remote
        for result in [
            _execute_single_tool("todo", "TodoWrite", {"tasks": []}, ".", state),
            *_execute_tool_batch([("todo2", "TodoWrite", {"tasks": []})], ".", None, state),
        ]:
            assert result["content"].startswith("ERROR:")
    assert storage_for_revision(state) == 2


def storage_for_revision(state):
    return state["_objective_storage_provider"]().store.load("session").revision
