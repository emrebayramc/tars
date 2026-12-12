"""Immutable, content-addressed acceptance records in the objective container."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_blob_container import (
    BlobAckUnknownError,
    BlobConflictError,
    BlobMissingError,
)
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import Node, Record


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class AcceptanceRecord(Record):
    session_id: str
    revision: int
    root_id: str
    node: Node
    evidence_origin: dict
    artifact_sha256: str
    artifact_content: str
    verifier: str
    criterion_id: str

    @property
    def id(self):
        return digest(self.model_dump())


_MAX_ACCEPTANCE_BYTES = 4 * 1024 * 1024


class BlobAcceptanceStore:
    """Create-only writes; unknown acknowledgements reconcile by exact-record reads."""

    def __init__(self, container):
        self.container = container

    def _name(self, sid, record_id):
        # Hash identities so caller text cannot select another blob namespace.
        return f"objective-acceptance/{digest(sid)}/{record_id}.json"

    def load(self, sid, record_id):
        if len(record_id) != 64 or any(c not in "0123456789abcdef" for c in record_id):
            raise ObjectiveRuntimeError(
                "invalid_acceptance",
                "acceptance_record_ids must be server-issued IDs from verified "
                "evidence; tool call IDs are not acceptance records",
            )
        try:
            payload, _ = self.container.read(
                self._name(sid, record_id), max_bytes=_MAX_ACCEPTANCE_BYTES,
            )
        except BlobMissingError:
            return None
        record = AcceptanceRecord.model_validate_json(payload)
        if record.session_id != sid or record.id != record_id:
            raise ObjectiveRuntimeError(
                "invalid_acceptance", "acceptance record integrity mismatch",
            )
        return record

    def put(self, record):
        prior = self.load(record.session_id, record.id)
        if prior is not None:
            if prior != record:
                raise ObjectiveRuntimeError("invalid_acceptance", "acceptance record changed")
            return record.id
        try:
            self.container.write(
                self._name(record.session_id, record.id),
                record.model_dump_json().encode(), token=None,
            )
        except (BlobConflictError, BlobAckUnknownError):
            # The deterministic ID is known before upload; never repeat the write.
            if self.load(record.session_id, record.id) != record:
                raise
        return record.id
