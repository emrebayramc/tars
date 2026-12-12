"""Shared Objective Tree fixtures."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError, ServiceResponseError
from azure.storage.blob import ContainerClient

from tars.agentic.objective.objective_blob_container import AzureBlobContainer
from tars.agentic.objective.objective_checkpoint import BlobObjectiveCheckpointStore
from tars.agentic.objective.objective_checkpoint_runtime import CheckpointedObjectiveRuntime
from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    ChangeSet,
    Node,
    ObjectiveState,
    Operation,
    ResolveNewObjective,
)
from tars.agentic.objective.objective_storage import ObjectiveStorage
from tars.agentic.objective.objective_store import CommitResult, ObjectiveStateStore


class JournalBlob:
    def __init__(self):
        self.payload = None
        self.generation = 0
        self.fail_phase = None
        self.lose_ack = False
        self.events = []

    def download_blob(self, **kwargs):
        assert kwargs["retry_to_secondary"] is False
        if self.payload is None:
            error = ResourceNotFoundError("absent")
            error.error_code = "BlobNotFound"
            raise error
        return SimpleNamespace(
            size=len(self.payload), readall=lambda: self.payload,
            properties=SimpleNamespace(etag=str(self.generation)),
        )

    def upload_blob(self, payload, **kwargs):
        import json

        phase = json.loads(payload)["phase"]
        self.events.append(phase)
        assert kwargs["retry_total"] == 0
        assert kwargs["retry_to_secondary"] is False
        if kwargs["match_condition"] == MatchConditions.IfMissing:
            assert "etag" not in kwargs
            if self.payload is not None:
                raise ResourceModifiedError("exists")
        elif kwargs["etag"] != str(self.generation):
            raise ResourceModifiedError("stale")
        if self.fail_phase == phase and not self.lose_ack:
            raise ServiceResponseError("failed")
        self.payload = payload
        self.generation += 1
        if self.fail_phase == phase:
            raise ServiceResponseError("ack lost")
        return {"etag": str(self.generation)}


@pytest.fixture
def boundary():
    blob = JournalBlob()
    container = Mock(spec=ContainerClient)
    container.url = "https://account.blob.core.windows.net/objectives"
    container.location_mode = "primary"
    container.get_blob_client.return_value = blob
    journal = BlobObjectiveCheckpointStore(AzureBlobContainer(container))
    store = Mock(spec=ObjectiveStateStore)
    durable = [None]
    store.load.side_effect = lambda sid: durable[0]

    def commit(operation, context):
        blob.events.append("tree_commit")
        reduced = reduce_objective_state(
            durable[0] or ObjectiveState(session_id="session"), operation, context,
        )
        if reduced.status == "applied":
            durable[0] = reduced.state
        return CommitResult(reduced.status, reduced.state, reduced.receipt, reduced.error)

    store.commit.side_effect = commit
    runtime = CheckpointedObjectiveRuntime(store, journal, "session")
    return runtime, journal, store, blob


@pytest.fixture
def live(boundary):
    runtime, journal, store, blob = boundary
    tree = runtime.intake("turn", "improve lift")
    item = next(iter(tree.interpretations.values()))
    root = Node(
        id="root",
        outcome="improve lift",
        criteria=[{"id": "done", "description": "lift improves"}],
        source=item.source,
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
    storage = ObjectiveStorage(store, journal)
    state = {
        "session_id": "session",
        "_current_turn_uid": "turn",
        "history": [{"role": "user", "turn_uid": "turn", "content": "improve lift"}],
        "_objective_storage_provider": lambda: storage,
        "tasks": [{"id": "legacy"}],
    }
    return state, storage, blob
