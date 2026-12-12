"""Write-ahead objective journal, independent of best-effort session snapshots."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal, Protocol

from pydantic import ValidationError

from tars.agentic.objective.objective_blob_container import BlobMissingError, BlobStoreError
from tars.agentic.objective.objective_state import Operation, Record


class ObjectiveCheckpointError(RuntimeError):
    """Checkpoint acknowledgement is missing; no objective write is authorized."""


class ObjectiveToolCall(Record):
    """Origin record created by server dispatch, never accepted from tool arguments."""

    turn_id: str
    call_id: str
    name: Literal["UpdateObjectiveTree", "NewPrDelivery"]
    arguments: dict


class PendingObjectiveOperation(Record):
    operation: Operation
    phase: Literal["prepared", "attempting", "settled"]
    tool_call: ObjectiveToolCall | None = None


@dataclass(frozen=True)
class ObjectiveCheckpoint:
    pending: PendingObjectiveOperation
    token: str


class ObjectiveCheckpointStore(Protocol):
    def discover_pending_sessions(self) -> list[str]: ...

    def load(self, session_id: str) -> ObjectiveCheckpoint | None: ...

    def write(
        self, pending: PendingObjectiveOperation, expected_token: str | None,
    ) -> ObjectiveCheckpoint:
        """Return only after conditional durable acknowledgement; otherwise raise."""
        ...


_MAX_CHECKPOINT_BYTES = 4 * 1024 * 1024


class BlobObjectiveCheckpointStore:
    """One retained journal slot per session; version tokens fence claims and settlement.

    A lost write acknowledgement is an error, even if the write succeeded. A fresh
    load determines the phase; an attempting phase never authorizes a fresh write.
    The container is provisioned by the caller, not this adapter.
    """

    def __init__(self, container):
        self._container = container

    def discover_pending_sessions(self) -> list[str]:
        """Read journals directly; hashed names never depend on session snapshots."""
        sessions = []
        try:
            for name in self._container.names("objective-pending/"):
                raw, _ = self._container.read(name, max_bytes=_MAX_CHECKPOINT_BYTES)
                pending = PendingObjectiveOperation.model_validate_json(raw)
                sid = pending.operation.session_id
                if name != self._name(sid):
                    raise ObjectiveCheckpointError("discovered checkpoint identity is invalid")
                # Settled intake may still have an unresolved interpretation in
                # the tree, so discovery must include retained settled journals.
                sessions.append(sid)
        except (BlobStoreError, ValidationError) as exc:
            raise ObjectiveCheckpointError("objective checkpoint discovery failed") from exc
        return sessions

    def _name(self, session_id: str) -> str:
        if not session_id.strip():
            raise ValueError("session ID must be nonempty")
        return f"objective-pending/{sha256(session_id.encode()).hexdigest()}.json"

    def load(self, session_id: str) -> ObjectiveCheckpoint | None:
        try:
            raw, token = self._container.read(
                self._name(session_id), max_bytes=_MAX_CHECKPOINT_BYTES,
            )
            pending = PendingObjectiveOperation.model_validate_json(raw)
        except BlobMissingError:
            return None
        except (BlobStoreError, ValidationError) as exc:
            raise ObjectiveCheckpointError("objective checkpoint could not be loaded") from exc
        if pending.operation.session_id != session_id:
            raise ObjectiveCheckpointError("checkpoint session is invalid")
        return ObjectiveCheckpoint(pending, token)

    def write(
        self, pending: PendingObjectiveOperation, expected_token: str | None,
    ) -> ObjectiveCheckpoint:
        pending = PendingObjectiveOperation.model_validate(pending.model_dump())
        payload = pending.model_dump_json().encode()
        if len(payload) > _MAX_CHECKPOINT_BYTES:
            raise ObjectiveCheckpointError("objective checkpoint exceeds size limit")
        try:
            token = self._container.write(
                self._name(pending.operation.session_id), payload, token=expected_token,
            )
        except BlobStoreError as exc:
            raise ObjectiveCheckpointError("checkpoint write was not acknowledged") from exc
        if not token:
            raise ObjectiveCheckpointError("checkpoint acknowledgement has no ETag")
        return ObjectiveCheckpoint(pending, token)
