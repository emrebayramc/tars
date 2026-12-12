from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceModifiedError,
    ResourceNotFoundError,
    ServiceResponseError,
)
from azure.storage.blob import ContainerClient

from tars.agentic.objective.objective_blob_container import AzureBlobContainer
from tars.agentic.objective.objective_blob_store import BlobObjectiveStateStore
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_state import (
    ChangeFocus,
    CreateNode,
    Criterion,
    Node,
    ObjectiveState,
    Operation,
    Source,
)
from tars.agentic.objective.objective_store import ObjectiveStoreError

SESSION = "SUKy1pRY8azk7X1i0N6wwcWm"
CONTEXT = ValidationContext(source_turn_id="198", authorized_user_turn_ids=frozenset({"198"}))


def root_operation(op_id="root"):
    return Operation(
        session_id=SESSION, id=op_id, expected_revision=0, source=Source(turn_id="198"),
        action=CreateNode(node=Node(
            id="lift", outcome="improve local model tier lift", source=Source(turn_id="198"),
            criteria=[Criterion(id="gain", description="Verified comparable improvement")],
        )),
    )


class MemoryBlob:
    def __init__(self):
        self.payload = None
        self.generation = 0
        self.before_write = None
        self.lose_ack = False
        self.fail_reads = False
        self.fail_write = None
        self.writes = []

    def download_blob(self, **kwargs):
        assert kwargs["retry_to_secondary"] is False
        if self.fail_reads:
            raise ServiceResponseError("read failed")
        if self.payload is None:
            error = ResourceNotFoundError("missing")
            error.error_code = "BlobNotFound"
            raise error
        payload = self.payload
        return SimpleNamespace(
            size=len(payload), properties=SimpleNamespace(etag=str(self.generation)),
            readall=lambda: payload,
        )

    def upload_blob(self, payload, **kwargs):
        self.writes.append(kwargs)
        if self.before_write:
            callback, self.before_write = self.before_write, None
            callback()
        if self.fail_write:
            raise self.fail_write
        if kwargs["match_condition"] == MatchConditions.IfMissing:
            assert "etag" not in kwargs
            if self.payload is not None:
                raise ResourceModifiedError("exists")
        else:
            assert kwargs["match_condition"] == MatchConditions.IfNotModified
            if kwargs["etag"] != str(self.generation):
                raise ResourceModifiedError("stale")
        assert kwargs["retry_total"] == 0
        assert kwargs["retry_to_secondary"] is False
        self.payload = payload
        self.generation += 1
        if self.lose_ack:
            raise ServiceResponseError("acknowledgement lost")


def store_for(blob):
    client = Mock(spec=ContainerClient)
    client.url = "https://account.blob.core.windows.net/objectives"
    client.location_mode = "primary"
    client.get_blob_client.return_value = blob
    return BlobObjectiveStateStore(AzureBlobContainer(client))


def test_initialization_update_and_restart_preserve_atomic_receipts():
    blob = MemoryBlob()
    store = store_for(blob)
    assert store.load(SESSION) is None
    assert store.get_receipt(SESSION, "absent") is None
    first = store.commit(root_operation(), CONTEXT)
    assert first.status == "applied"
    second = store.commit(Operation(
        session_id=SESSION, id="focus", expected_revision=1, source=Source(turn_id="198"),
        action=ChangeFocus(root_id="lift", active_node_id="lift"),
    ), CONTEXT)
    assert second.status == "applied"
    restored = store_for(blob).load(SESSION)
    assert restored == second.state
    assert restored.revision == 2
    assert restored.active_node_id == "lift"
    assert store.get_receipt(SESSION, "root") == first.receipt
    first.state.nodes["lift"].outcome = "caller mutation"
    assert store.load(SESSION).nodes["lift"].outcome == "improve local model tier lift"
    assert len(blob.writes) == 2




def test_lost_ack_is_recovered_from_receipt_without_second_write():
    blob = MemoryBlob()
    blob.lose_ack = True
    store = store_for(blob)
    result = store.commit(root_operation(), CONTEXT)
    assert result.status == "already_applied"
    assert result.receipt.revision == 1
    retry = store.commit(root_operation(), CONTEXT)
    assert retry.status == "already_applied"
    assert len(blob.writes) == 1
    assert store.load(SESSION).revision == 1




def test_rejected_write_and_initial_read_failure_are_not_success():
    blob = MemoryBlob()
    store = store_for(blob)
    blob.fail_write = HttpResponseError("forbidden")
    blob.fail_write.status_code = 403
    assert store.commit(root_operation(), CONTEXT).status == "persistence_failure"
    blob.fail_reads = True
    assert store.commit(root_operation(), CONTEXT).status == "persistence_failure"
    with pytest.raises(ObjectiveStoreError):
        store.load(SESSION)
    assert blob.payload is None




def test_corrupt_or_wrong_session_record_fails_closed():
    blob = MemoryBlob()
    store = store_for(blob)
    for payload in (b"not json", ObjectiveState(session_id="other").model_dump_json().encode()):
        blob.payload = payload
        with pytest.raises(ObjectiveStoreError):
            store.load(SESSION)
        assert store.commit(root_operation(), CONTEXT).status == "persistence_failure"
    assert not blob.writes


def test_secondary_endpoint_and_empty_session_are_rejected():
    client = ContainerClient(
        "https://account-secondary.blob.core.windows.net", "objectives",
    )
    with pytest.raises(ValueError, match="primary"):
        AzureBlobContainer(client)
    with pytest.raises(ValueError, match="nonempty"):
        store_for(MemoryBlob()).load("")


def test_real_sdk_emits_conditional_headers_without_network():
    from io import BytesIO

    from azure.core.pipeline.transport import RequestsTransport
    from requests import Response, Session
    from requests.adapters import BaseAdapter

    requests = []

    class StubAdapter(BaseAdapter):
        def send(self, request, **kwargs):
            requests.append(request)
            response = Response()
            response.status_code = 201
            response.headers = {"etag": '"v1"', "x-ms-request-id": "test"}
            response._content = b""
            response.raw = BytesIO(b"")
            response.request = request
            return response

        def close(self):
            pass

    session = Session()
    session.mount("https://", StubAdapter())
    client = ContainerClient(
        "https://account.blob.core.windows.net", "objectives",
        transport=RequestsTransport(session=session),
    )
    store = BlobObjectiveStateStore(AzureBlobContainer(client))
    store._read = Mock(return_value=(None, None))
    first = store.commit(root_operation(), CONTEXT)
    assert first.status == "applied"
    store._read.return_value = (first.state, '"v1"')
    second = store.commit(Operation(
        session_id=SESSION, id="focus", expected_revision=1, source=Source(turn_id="198"),
        action=ChangeFocus(root_id="lift"),
    ), CONTEXT)
    assert second.status == "applied"
    assert len(requests) == 2
    assert all(request.method == "PUT" for request in requests)
    assert requests[0].headers["If-None-Match"] == "*"
    assert requests[1].headers["If-Match"] == '"v1"'
