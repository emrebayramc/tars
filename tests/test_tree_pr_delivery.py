"""Offline journal qualification: never execute real Git or GitHub writes."""

import json
from unittest.mock import Mock

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError, ServiceResponseError
from azure.storage.blob import ContainerClient

from tars.agentic.objective.objective_blob_container import AzureBlobContainer
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    Node,
    Operation,
    ResolveNewObjective,
)
from tars.agentic.objective.objective_storage import ObjectiveStorage, intake_objective_turn
from tars.agentic.objective.objective_tool import execute_objective_update
from tars.agentic.pull_requests.delivery_completion import DELIVERY_CRITERIA
from tars.agentic.pull_requests.delivery_execution import require_no_pending_delivery
from tars.agentic.pull_requests.delivery_journal import BlobDeliveryJournalStore
from tars.agentic.pull_requests.tree_pr_delivery import execute_tree_delivery, recover_delivery
from tars.agentic.tools.tool_batch_entry import execute_tool_batch as _execute_tool_batch
from tests.helpers import MemoryAcceptanceStore

HEAD = "a" * 40
INITIAL = "b" * 40
URL = "https://github.com/org/repo/pull/7"
ARGS = {
    "delivery_node_id": "root",
    "expected_revision": 2,
    "head_ref": "feature",
    "base_ref": "main",
    "title": "Deliver",
    "body": "Summary\n\nDetails",
    "commit_message": "deliver",
    "validation_command": "pytest -q test.py",
    "intended_paths": ["src/a.py"],
}


class DeliveryBlob:
    def __init__(self):
        self.payload = None
        self.generation = 0
        self.fail_stage = None
        self.fail_phase = None
        self.lose_ack = False

    def download_blob(self, **kwargs):
        from types import SimpleNamespace

        if self.payload is None:
            error = ResourceNotFoundError("absent")
            error.error_code = "BlobNotFound"
            raise error
        return SimpleNamespace(
            size=len(self.payload),
            readall=lambda: self.payload,
            properties=SimpleNamespace(etag=str(self.generation)),
        )

    def upload_blob(self, payload, **kwargs):
        if kwargs["match_condition"] == MatchConditions.IfMissing:
            assert "etag" not in kwargs
            if self.payload is not None:
                raise ResourceModifiedError("exists")
        elif kwargs["etag"] != str(self.generation):
            raise ResourceModifiedError("stale")
        assert kwargs["retry_total"] == 0
        journal = json.loads(payload)
        record = next(iter(journal["deliveries"].values()))
        stage = record["stages"].get(self.fail_stage, {})
        fail = self.fail_stage is not None and stage.get("phase") == self.fail_phase
        if fail and not self.lose_ack:
            raise ServiceResponseError("write failed")
        self.payload = payload
        self.generation += 1
        if fail:
            raise ServiceResponseError("ack lost")
        return {"etag": str(self.generation)}


@pytest.fixture
def delivery_live(boundary, tmp_path, monkeypatch):
    runtime, checkpoints, store, objective_blob = boundary
    tree = runtime.intake("turn", "deliver PR")
    item = next(iter(tree.interpretations.values()))
    root = Node(
        id="root",
        outcome="deliver PR",
        source=item.source,
        criteria=[{"id": k, "description": v} for k, v in DELIVERY_CRITERIA.items()],
    )
    runtime.commit(
        Operation(
            session_id="session",
            id="resolve",
            expected_revision=1,
            source=item.source,
            action=ChangeSet(
                actions=[
                    ResolveNewObjective(interpretation_id=item.id, root=root),
                    ChangeFocus(root_id="root", active_node_id="root"),
                ]
            ),
        ),
        ValidationContext(source_turn_id="turn", authorized_user_turn_ids=frozenset({"turn"})),
    )
    blob = DeliveryBlob()
    container = Mock(spec=ContainerClient)
    container.url = "https://account.blob.core.windows.net/objectives"
    container.location_mode = "primary"
    container.get_blob_client.return_value = blob
    storage = ObjectiveStorage(
        store, checkpoints, deliveries=BlobDeliveryJournalStore(AzureBlobContainer(container))
    )
    state = {
        "session_id": "session",
        "_current_turn_uid": "turn",
        "history": [{"role": "user", "turn_uid": "turn", "content": "deliver PR"}],
        "_objective_storage_provider": lambda: storage,
    }
    calls = []
    outputs = {
        "workspace": str(tmp_path),
        "repository": json.dumps(
            {
                "nameWithOwner": "org/repo",
                "url": "https://github.com/org/repo",
                "defaultBranchRef": {"name": "main"},
            }
        ),
        "origin": "git@github.com:org/repo.git",
        "initial_head": INITIAL,
        "checkout_branch": "feature",
        "unstaged": "src/a.py\0",
        "staged": "",
        "untracked": "",
        "post_validation_status": " M src/a.py\0",
        "local_head": HEAD,
        "remote_head": f"{HEAD}\trefs/heads/feature",
        "pr_create": URL,
        "pr_head": json.dumps(
            {
                "url": URL,
                "state": "OPEN",
                "headRefOid": HEAD,
                "headRefName": "feature",
                "baseRefName": "main",
                "isCrossRepository": False,
            }
        ),
        "final_head": HEAD,
        "working_tree": "",
        "commit_paths": "src/a.py\0",
    }

    def execute(argv, cwd, state, timeout):
        journal = storage.deliveries.load("session").journal
        delivery = next(iter(journal.deliveries.values()))
        stage = next(reversed(delivery.stages))
        assert delivery.stages[stage].phase == "attempting"
        assert delivery.stages[stage].argv == argv
        calls.append(stage)
        return {"returncode": 0, "stdout": outputs.get(stage, ""), "stderr": ""}

    monkeypatch.setattr("tars.agentic.pull_requests.delivery_execution.run_checkout_command", execute)

    def unavailable(*args, **kwargs):
        raise ObjectiveRuntimeError("delivery_unknown", "receipt recovery blocked: no inspector")

    monkeypatch.setattr("tars.agentic.pull_requests.delivery_reconciliation.run_checkout_command", unavailable)
    return state, storage, blob, objective_blob, tmp_path, calls, outputs






def completed_delivery_child(delivery_live):
    state, storage, _, _, cwd, _, _ = delivery_live
    storage.acceptances = MemoryAcceptanceStore()
    execute_objective_update({"expected_revision": 2, "actions": [
        {"kind": "create_node", "id": "delivery-step", "parent_id": "root",
         "outcome": "Deliver the PR", "criteria": [
             {"id": key, "description": description}
             for key, description in DELIVERY_CRITERIA.items()
         ]},
        {"kind": "change_focus", "root_id": "root", "active_node_id": "delivery-step"},
    ]}, state, "focus-delivery")
    result = json.loads(execute_tree_delivery({
        **ARGS, "delivery_node_id": "delivery-step", "expected_revision": 3,
    }, str(cwd), state, "deliver-child"))
    assert result["status"] == "succeeded"
    assert storage.store.load("session").nodes["delivery-step"].status == "completed"
    return state, storage






@pytest.mark.parametrize("phase", ["prepared", "attempting", "settled"])
@pytest.mark.parametrize("lose_ack", [False, True])
def test_stage_lost_ack_never_replays(delivery_live, phase, lose_ack):
    state, storage, blob, _, cwd, calls, _ = delivery_live
    blob.fail_stage, blob.fail_phase, blob.lose_ack = "commit", phase, lose_ack
    with pytest.raises(Exception, match="not acknowledged"):
        execute_tree_delivery(ARGS, str(cwd), state, "call")
    assert calls.count("commit") == (1 if phase == "settled" else 0)
    before = list(calls)
    blob.fail_stage = None
    with pytest.raises(ObjectiveRuntimeError, match="receipt recovery blocked"):
        recover_delivery(state, storage, "session")
    with pytest.raises(ObjectiveRuntimeError, match="durable delivery journal"):
        require_no_pending_delivery(storage, "session")
    assert calls == before
    assert storage.store.load("session").nodes["root"].status == "active"




def test_intake_and_mutation_blocked_during_unknown_delivery(delivery_live):
    state, storage, blob, _, cwd, _, _ = delivery_live
    blob.fail_stage, blob.fail_phase = "commit", "attempting"
    with pytest.raises(Exception):
        execute_tree_delivery(ARGS, str(cwd), state, "call")
    blob.fail_stage = None
    with pytest.raises(ObjectiveRuntimeError):
        intake_objective_turn(state, "deliver PR")
    from tars.agentic.objective.objective_tool import require_objective_mutation

    with pytest.raises(ObjectiveRuntimeError, match="durable delivery journal"):
        require_objective_mutation(state)
    assert storage.store.load("session").revision == 2




def test_mixed_delivery_batch_is_rejected_without_any_execution(delivery_live):
    state, _, _, _, cwd, calls, _ = delivery_live
    results = _execute_tool_batch(
        [("call", "NewPrDelivery", ARGS), ("shell", "Shell", {"command": "git push"})],
        str(cwd),
        None,
        state,
    )
    assert all(r["content"].startswith("BLOCKED:") for r in results)
    assert calls == []




@pytest.mark.parametrize("stage", ["local_head", "remote_head"])
def test_failed_verification_stops_before_next_external_write(delivery_live, stage):
    state, storage, _, _, cwd, calls, outputs = delivery_live
    outputs[stage] = "invalid"
    with pytest.raises(ObjectiveRuntimeError, match="SHA"):
        execute_tree_delivery(ARGS, str(cwd), state, "call")
    assert "pr_create" not in calls
    if stage == "local_head":
        assert "push" not in calls
    assert storage.store.load("session").nodes["root"].status == "active"
