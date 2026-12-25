"""Runtime-facing objective lifecycle; callers must wire it before legacy writers."""
from __future__ import annotations

import json
from hashlib import sha256

from tars.agentic.objective.objective_reducer import ValidationContext, reduce_objective_state
from tars.agentic.objective.objective_state import ObjectiveState, Operation, RecordTurn, Source
from tars.agentic.objective.objective_store import CommitResult, ObjectiveStateStore, ObjectiveStoreError


class ObjectiveRuntimeError(RuntimeError):
    """No execution or projection publication is authorized by this result."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


ObjectiveRuntimeBlocked = ObjectiveRuntimeError

REVIEW_OBSERVATION_TOOLS = frozenset({
    "AskQuestion", "SelectPrWork", "GetPullRequestSnapshot", "GetPullRequestFile",
    "GetPullRequestReviewHistory",
    "GetObjectiveConstraint", "ListObjectiveWork",
    "ListInvocationEvidence", "Read", "ReadChatAttachment", "QueryChatAttachment", "ViewImage",
    "ReadSkill", "ReadProjectContext", "FileOutline", "Grep", "Glob",
    "MCPListTools", "GetUsageStats",
})
OBSERVATION_TOOLS = REVIEW_OBSERVATION_TOOLS | frozenset({
    "AskQuestion", "GetUsageStats", "MCPListTools", "RequestToolPack",
    "SemanticSearch", "WebFetch", "WebSearch", "browser_console", "browser_network",
    "browser_screenshot", "browser_snapshot", "browser_connect", "browser_tabs", "browser_select_tab",
    "ListSessions",
})


def observation_tools_for_state(state):
    return REVIEW_OBSERVATION_TOOLS if state.get("_review_task") else OBSERVATION_TOOLS


class ObjectiveRuntime:
    """One session gateway, with no authoritative in-memory state cache.

    The caller must checkpoint the exact operation before calling ``commit`` and
    supply unresolved operations to ``resume`` after restart. This class does not
    persist that checkpoint, grant user authorization, or execute side effects.
    """

    def __init__(self, store: ObjectiveStateStore, session_id: str):
        if not session_id.strip():
            raise ValueError("session ID must be nonempty")
        self._store = store
        self.session_id = session_id
        self._uncertain: Operation | None = None

    def _load(self) -> ObjectiveState:
        state = self._store.load(self.session_id)
        if state is None:
            return ObjectiveState(session_id=self.session_id)
        # Do not allow mutation of an adapter's returned object to become a write.
        state = ObjectiveState.model_validate(state.model_dump())
        if state.session_id != self.session_id:
            raise ObjectiveStoreError("objective record belongs to another session")
        return state

    def resume(
        self, *, context: ValidationContext | None = None,
        pending_operation: Operation | None = None,
    ) -> ObjectiveState:
        """Reload authority; receipt absence never resolves an uncertain write."""
        pending = self._uncertain if pending_operation is None else pending_operation
        if self._uncertain is not None and pending != self._uncertain:
            raise ObjectiveRuntimeBlocked("commit_unknown", "another commit is unresolved")
        if pending is not None:
            if pending.session_id != self.session_id:
                raise ValueError("pending operation belongs to another session")
            self._uncertain = pending.model_copy(deep=True)
            if context is None:
                raise ObjectiveRuntimeBlocked(
                    "commit_unknown", "reconciliation needs trusted context",
                )
        state = self._load()
        if pending is not None:
            if not any(receipt.operation.id == pending.id for receipt in state.history):
                raise ObjectiveRuntimeBlocked("commit_unknown", "pending commit has no receipt")
            reduced = reduce_objective_state(state, pending, context)
            if reduced.status != "already_applied":
                raise ObjectiveRuntimeBlocked(reduced.status, reduced.error)
            self._uncertain = None
        return state

    def commit(self, operation: Operation, context: ValidationContext) -> CommitResult:
        """Publish only confirmed commits; never rebase a rejected operation."""
        operation = Operation.model_validate(operation.model_dump())
        if operation.session_id != self.session_id:
            raise ValueError("operation belongs to another session")
        if self._uncertain is not None:
            raise ObjectiveRuntimeBlocked("commit_unknown", "reconcile pending commit first")
        result = self._store.commit(operation, context)
        if result.status == "commit_unknown":
            self._uncertain = operation
        if result.status not in {"applied", "already_applied"}:
            raise ObjectiveRuntimeBlocked(result.status, result.error)
        if result.state is None or result.receipt is None:
            self._uncertain = operation
            raise ObjectiveRuntimeBlocked(
                "commit_unknown", "confirmed commit lacks state or receipt",
            )
        state = ObjectiveState.model_validate(result.state.model_dump())
        if (
            state.session_id != self.session_id
            or result.receipt.operation != operation
            or result.receipt not in state.history
        ):
            self._uncertain = operation
            raise ObjectiveRuntimeBlocked(
                "commit_unknown", "commit receipt does not match operation",
            )
        return CommitResult(
            result.status, state, result.receipt.model_copy(deep=True), result.error,
        )

    def prepare_turn(
        self, turn_id: str, user_text: str, *, primary_agent=False, source_kind=None,
    ) -> Operation | None:
        """Prepare intake before classification; checkpoint before committing it.

        A recorded turn returns None, including an already-resolved turn on resume.
        Changed text under the same turn ID is rejected, not treated as a new turn.
        """
        source = Source(turn_id=turn_id)
        if not user_text.strip():
            raise ValueError("user text must be nonempty")
        state = self.resume()
        for item in state.interpretations.values():
            if item.source.turn_id == turn_id:
                if item.user_text != user_text:
                    raise ObjectiveRuntimeBlocked(
                        "invalid_operation", "turn ID reused with different text",
                    )
                return None
        key = sha256(json.dumps([self.session_id, turn_id]).encode()).hexdigest()
        from tars.agentic.primary.primary_request_provenance import RequestAdmission

        return Operation(
            session_id=self.session_id, id=f"intake:{key}", expected_revision=state.revision,
            source=source,
            action=RecordTurn(interpretation_id=f"turn:{key}", user_text=user_text),
            intake_transition=(
                RequestAdmission(
                    request_admission="primary", source_kind=source_kind,
                ).model_dump(exclude_none=True)
                if primary_agent else None
            ),
        )

    def require_execution_state(self) -> ObjectiveState:
        """Fresh dispatch gate, not a lease covering subsequent external actions."""
        state = self.resume()
        if not state.mutation_allowed:
            raise ObjectiveRuntimeBlocked("pending_interpretation", "resolve incoming turns first")
        if state.focused_root_id is None or state.active_node_id is None:
            raise ObjectiveRuntimeBlocked(
                "no_active_objective", "select executable objective work first",
            )
        node = state.nodes[state.active_node_id]
        while True:
            if node.status in {"blocked", "completed", "cancelled", "superseded"}:
                raise ObjectiveRuntimeBlocked(
                    "closed_objective", "active ancestry is closed or blocked",
                )
            if node.parent_id is None:
                break
            node = state.nodes[node.parent_id]
        return state

    def require_observation_state(self) -> ObjectiveState:
        """Read-only tools need a committed goal, not an executable child step."""
        state = self.resume()
        if not state.mutation_allowed:
            raise ObjectiveRuntimeBlocked("pending_interpretation", "resolve incoming turns first")
        if state.focused_root_id is None:
            raise ObjectiveRuntimeBlocked("no_active_objective", "select an objective first")
        return state
