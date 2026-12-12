"""Checkpointed intake and restart boundary for the Objective Tree gateway."""
from __future__ import annotations

from tars.agentic.objective.objective_checkpoint import (
    ObjectiveCheckpoint,
    ObjectiveCheckpointStore,
    ObjectiveToolCall,
    PendingObjectiveOperation,
)
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntime, ObjectiveRuntimeError
from tars.agentic.objective.objective_state import ObjectiveState, Operation
from tars.agentic.objective.objective_store import ObjectiveStateStore


class CheckpointedObjectiveRuntime:
    """No classification or side effect belongs inside this commit boundary.

    Ordering: persist exact operation; claim attempting via CAS; commit tree;
    settle journal; return committed state. Failure at any boundary blocks the
    caller. Recovery never rebases an operation or repeats an external action.
    Trusted context must be rebuilt from authenticated turn/evidence records,
    not recovered from model arguments or permissions stored in the journal.
    """

    def __init__(
        self, store: ObjectiveStateStore, checkpoints: ObjectiveCheckpointStore,
        session_id: str,
    ):
        self._store = store
        self._checkpoints = checkpoints
        self.session_id = session_id

    def _gateway(self) -> ObjectiveRuntime:
        return ObjectiveRuntime(self._store, self.session_id)

    def _settle(self, checkpoint: ObjectiveCheckpoint) -> None:
        self._checkpoints.write(
            checkpoint.pending.model_copy(update={"phase": "settled"}),
            checkpoint.token,
        )

    def _attempt(
        self, checkpoint: ObjectiveCheckpoint, context: ValidationContext,
    ) -> ObjectiveState:
        operation = checkpoint.pending.operation
        if (operation.source.turn_id, operation.source.call_id) != (
            context.source_turn_id, context.source_call_id,
        ):
            raise ValueError("recovery source does not match trusted context")
        # Only the worker receiving this CAS acknowledgement may attempt commit.
        claimed = self._checkpoints.write(
            checkpoint.pending.model_copy(update={"phase": "attempting"}),
            checkpoint.token,
        )
        try:
            result = self._gateway().commit(claimed.pending.operation, context)
        except ObjectiveRuntimeError as exc:
            if exc.status in {"revision_conflict", "invalid_operation", "persistence_failure"}:
                self._settle(claimed)
            raise
        self._settle(claimed)
        return result.state

    def resume(self, context: ValidationContext | None = None) -> ObjectiveState:
        checkpoint = self._checkpoints.load(self.session_id)
        if checkpoint is None or checkpoint.pending.phase == "settled":
            return self._gateway().resume()
        if context is None:
            raise ObjectiveRuntimeError("pending_checkpoint", "recovery needs trusted context")
        if checkpoint.pending.phase == "prepared":
            return self._attempt(checkpoint, context)
        # Absence is not proof that the original conditional request cannot finish.
        state = self._gateway().resume(
            pending_operation=checkpoint.pending.operation, context=context,
        )
        self._settle(checkpoint)
        return state

    def commit(
        self, operation: Operation, context: ValidationContext,
        *, tool_call: ObjectiveToolCall | None = None,
    ) -> ObjectiveState:
        operation = Operation.model_validate(operation.model_dump())
        if operation.session_id != self.session_id:
            raise ValueError("operation belongs to another session")
        if (operation.source.turn_id, operation.source.call_id) != (
            context.source_turn_id, context.source_call_id,
        ):
            raise ValueError("operation source does not match trusted context")
        checkpoint = self._checkpoints.load(self.session_id)
        if checkpoint is not None and checkpoint.pending.phase != "settled":
            if (
                checkpoint.pending.operation != operation
                or checkpoint.pending.tool_call != tool_call
            ):
                raise ObjectiveRuntimeError("pending_checkpoint", "another operation is pending")
            return self.resume(context)
        prepared = self._checkpoints.write(
            PendingObjectiveOperation(operation=operation, phase="prepared", tool_call=tool_call),
            checkpoint.token if checkpoint is not None else None,
        )
        return self._attempt(prepared, context)

    def intake(
        self, turn_id: str, user_text: str, *, primary_agent=False, source_kind=None,
    ) -> ObjectiveState:
        context = ValidationContext(source_turn_id=turn_id)
        checkpoint = self._checkpoints.load(self.session_id)
        if checkpoint is not None and checkpoint.pending.phase != "settled":
            operation = checkpoint.pending.operation
            # Do not accidentally resume another turn under the latest turn's identity.
            from tars.agentic.objective.objective_state import RecordTurn

            if (
                operation.source.turn_id != turn_id
                or not isinstance(operation.action, RecordTurn)
                or operation.action.user_text != user_text
            ):
                raise ObjectiveRuntimeError(
                    "pending_checkpoint", "recover the prior operation first",
                )
            self.resume(context)
        operation = self._gateway().prepare_turn(
            turn_id, user_text, primary_agent=primary_agent, source_kind=source_kind,
        )
        if operation is None:
            return self.resume()
        return self.commit(operation, context)

    def require_execution_state(self) -> ObjectiveState:
        self.resume()
        return self._gateway().require_execution_state()

    def require_observation_state(self) -> ObjectiveState:
        self.resume()
        return self._gateway().require_observation_state()
