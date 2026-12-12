"""Durable, discoverable delivery journal, separate from objective checkpoints."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import Field, ValidationError

from tars.agentic.objective.objective_blob_container import BlobMissingError, BlobStoreError
from tars.agentic.objective.objective_checkpoint import ObjectiveCheckpointError, ObjectiveToolCall
from tars.agentic.objective.objective_state import Node, Record


def digest(value) -> str:
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


class DeliveryStage(Record):
    argv: list[str]
    phase: Literal["prepared", "attempting", "settled"] = "prepared"
    started_at: str
    finished_at: str | None = None
    receipt: dict | None = None
    receipt_digest: str | None = None


class Delivery(Record):
    id: str
    origin: ObjectiveToolCall
    expected_revision: int
    node: Node
    root_id: str
    repository_path: str
    executor_id: str
    body: str
    reported_usage: dict | None = None
    stages: dict[str, DeliveryStage] = Field(default_factory=dict)
    observations: dict[str, DeliveryStage] = Field(default_factory=dict)
    facts: dict = Field(default_factory=dict)
    delivery_status: Literal["pending", "unknown", "failed", "verified"] = "pending"
    completion_status: Literal["pending", "committed", "revision_conflict"] = "pending"
    committed_revision: int | None = None
    error: str = ""


class DeliveryJournal(Record):
    session_id: str
    active_id: str | None = None
    deliveries: dict[str, Delivery] = Field(default_factory=dict)


@dataclass(frozen=True)
class JournalSnapshot:
    journal: DeliveryJournal
    token: str


_MAX_JOURNAL_BYTES = 4 * 1024 * 1024


class BlobDeliveryJournalStore:
    """One conditional slot per session retaining exact origins; no acknowledgement retries."""

    def __init__(self, container):
        self.container = container

    def _name(self, sid):
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError("delivery journal needs session identity")
        return f"delivery-journals/{sha256(sid.encode()).hexdigest()}.json"

    def load(self, sid):
        try:
            raw, token = self.container.read(self._name(sid), max_bytes=_MAX_JOURNAL_BYTES)
            journal = DeliveryJournal.model_validate_json(raw)
        except BlobMissingError:
            return None
        except (BlobStoreError, ValidationError) as exc:
            raise ObjectiveCheckpointError("delivery journal load failed") from exc
        if journal.session_id != sid:
            raise ObjectiveCheckpointError("delivery journal identity is invalid")
        return JournalSnapshot(journal, token)

    def write(self, journal, expected_token):
        journal = DeliveryJournal.model_validate(journal.model_dump())
        payload = journal.model_dump_json().encode()
        if len(payload) > _MAX_JOURNAL_BYTES:
            raise ObjectiveCheckpointError("delivery journal exceeds size limit")
        try:
            token = self.container.write(
                self._name(journal.session_id), payload, token=expected_token,
            )
        except BlobStoreError as exc:
            raise ObjectiveCheckpointError("delivery journal write not acknowledged") from exc
        if not token:
            raise ObjectiveCheckpointError("delivery journal acknowledgement has no ETag")
        return JournalSnapshot(journal, token)

    def discover_pending_sessions(self):
        sessions = []
        try:
            for name in self.container.names("delivery-journals/"):
                raw, _ = self.container.read(name, max_bytes=_MAX_JOURNAL_BYTES)
                journal = DeliveryJournal.model_validate_json(raw)
                if name != self._name(journal.session_id):
                    raise ObjectiveCheckpointError("discovered delivery identity is invalid")
                if journal.active_id is not None:
                    sessions.append(journal.session_id)
        except (BlobStoreError, ValidationError) as exc:
            raise ObjectiveCheckpointError("delivery journal discovery failed") from exc
        return sessions
