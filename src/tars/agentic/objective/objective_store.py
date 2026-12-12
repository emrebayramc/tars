"""Storage-independent objective commit boundary; no runtime publication occurs here."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_state import ObjectiveState, Operation, Receipt


class ObjectiveStoreError(RuntimeError):
    """The authoritative record could not be read or validated."""


@dataclass(frozen=True)
class CommitResult:
    status: Literal[
        "applied", "already_applied", "revision_conflict", "invalid_operation",
        "persistence_failure", "commit_unknown",
    ]
    # Never a speculative candidate: absent when durable state cannot be established.
    state: ObjectiveState | None = None
    receipt: Receipt | None = None
    error: str = ""


class ObjectiveStateStore(Protocol):
    """Receipts and state must commit atomically before success is returned.

    A missing record is revision zero. Initialization is part of the first commit,
    not an unconditional save. Load failures raise ObjectiveStoreError. Failed or
    uncertain commits never authorize publication; retry the exact operation ID
    after checking its receipt, rather than rebasing it or repeating tool actions.
    Implementations must use the primary authoritative endpoint.
    """

    def load(self, session_id: str) -> ObjectiveState | None: ...

    def get_receipt(self, session_id: str, operation_id: str) -> Receipt | None: ...

    def commit(self, operation: Operation, context: ValidationContext) -> CommitResult: ...
