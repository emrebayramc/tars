"""Conditional objective-state commits, separate from ordinary session JSON checkpoints."""
from __future__ import annotations

import zlib
from hashlib import sha256

from pydantic import ValidationError

from tars.agentic.objective.objective_blob_container import (
    BlobAckUnknownError,
    BlobConflictError,
    BlobMissingError,
    BlobStoreError,
    BlobUnavailableError,
)
from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state
from tars.agentic.objective.objective_state import ObjectiveState, Operation, Receipt
from tars.agentic.objective.objective_store import CommitResult, ObjectiveStoreError

# Keep the complete receipt history until it has an archival contract.
MAX_RECORD_BYTES = 4 * 1024 * 1024
MAX_DECODED_BYTES = 64 * 1024 * 1024
_COMPRESSED_PREFIX = b"TARS-OBJECTIVE-ZLIB-v1\n"


def _encode_record(payload: bytes) -> bytes:
    if len(payload) > MAX_DECODED_BYTES:
        raise ObjectiveStoreError("objective record exceeds decoded size limit")
    return _COMPRESSED_PREFIX + sha256(payload).hexdigest().encode("ascii") + b"\n" + zlib.compress(payload)


def _decode_record(payload: bytes) -> bytes:
    if not payload.startswith(_COMPRESSED_PREFIX):
        return payload  # Existing JSON records migrate on their next successful commit.
    digest, separator, compressed = payload[len(_COMPRESSED_PREFIX):].partition(b"\n")
    if not separator or len(digest) != 64:
        raise ObjectiveStoreError("invalid objective record envelope")
    try:
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(compressed, MAX_DECODED_BYTES + 1)
        if (len(decoded) > MAX_DECODED_BYTES or not decoder.eof
                or decoder.unused_data or decoder.unconsumed_tail):
            raise ObjectiveStoreError("invalid objective record compression")
        decoded += decoder.flush()
    except zlib.error as exc:
        raise ObjectiveStoreError("invalid objective record compression") from exc
    if len(decoded) > MAX_DECODED_BYTES or sha256(decoded).hexdigest().encode("ascii") != digest:
        raise ObjectiveStoreError("objective record integrity check failed")
    return decoded


class BlobObjectiveStateStore:
    """Commit objective state through a conditional-write blob container.

    The store neither provisions resources nor retries writes: ambiguous outcomes
    require receipt reconciliation.
    """

    def __init__(self, container):
        self._container = container

    def _name(self, session_id: str) -> str:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session ID must be nonempty")
        return f"objectives/{sha256(session_id.encode('utf-8')).hexdigest()}.json"

    def _read(self, session_id: str) -> tuple[ObjectiveState | None, str | None]:
        name = self._name(session_id)
        try:
            raw, token = self._container.read(name, max_bytes=MAX_RECORD_BYTES)
            state = ObjectiveState.model_validate_json(_decode_record(raw))
        except BlobMissingError:
            return None, None
        except (BlobStoreError, ValidationError) as exc:
            raise ObjectiveStoreError("objective record could not be loaded") from exc
        if state.session_id != session_id:
            raise ObjectiveStoreError("objective record belongs to another session")
        return state, token

    def load(self, session_id: str) -> ObjectiveState | None:
        return self._read(session_id)[0]

    def get_receipt(self, session_id: str, operation_id: str) -> Receipt | None:
        state = self.load(session_id)
        if state is None:
            return None
        return next((item for item in state.history if item.operation.id == operation_id), None)

    def _reconcile(
        self, operation: Operation, context: ValidationContext, *, uncertain: bool,
    ) -> CommitResult:
        try:
            latest = self.load(operation.session_id)
        except ObjectiveStoreError:
            return CommitResult(
                "commit_unknown" if uncertain else "persistence_failure",
                error="could not read authoritative state after write failure",
            )
        if latest is not None and any(
            item.operation.id == operation.id for item in latest.history
        ):
            result = reduce_objective_state(latest, operation, context)
            return CommitResult(result.status, result.state, result.receipt, result.error)
        if uncertain:
            # Absence is not proof that a timed-out request cannot finish later.
            return CommitResult(
                "commit_unknown", error="write acknowledgement lost; receipt absent",
            )
        return CommitResult("revision_conflict", latest, error="conditional write rejected")

    def commit(self, operation: Operation, context: ValidationContext) -> CommitResult:
        try:
            current, etag = self._read(operation.session_id)
        except ObjectiveStoreError:
            return CommitResult("persistence_failure", error="could not load authoritative state")
        state = current if current is not None else ObjectiveState(session_id=operation.session_id)
        reduced = reduce_objective_state(state, operation, context)
        if reduced.status != "applied":
            return CommitResult(reduced.status, current, reduced.receipt, reduced.error)
        try:
            payload = _encode_record(reduced.state.model_dump_json().encode("utf-8"))
        except ObjectiveStoreError as exc:
            return CommitResult("persistence_failure", current, error=str(exc))
        if len(payload) > MAX_RECORD_BYTES:
            return CommitResult("persistence_failure", current, error="objective record too large")
        try:
            self._container.write(self._name(operation.session_id), payload, token=etag)
        except BlobConflictError:
            return self._reconcile(operation, context, uncertain=False)
        except BlobAckUnknownError:
            return self._reconcile(operation, context, uncertain=True)
        except BlobUnavailableError:
            return CommitResult("persistence_failure", current, error="storage rejected write")
        return CommitResult("applied", reduced.state, reduced.receipt)
