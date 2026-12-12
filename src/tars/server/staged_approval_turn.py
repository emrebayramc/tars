"""Prepare approval continuations without changing the live approval grant."""
from __future__ import annotations

from typing import Any

from tars.execution_approval import bind_approval_transition, capture_approval_transition
from tars.server.approval_admission_recovery import UNSTARTED_APPROVAL, staged_approval_recovery_record
from tars.server.session_store import save_staged_turn
from tars.transcripts.writer import record_user


class StagedApprovalTurn:
    def __init__(self, state: dict[str, Any], *, owner_id: str) -> None:
        self.live = state
        self._owner_id = owner_id
        self._source_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        self._before = dict(state)
        self.draft = dict(
            self._before,
            history=[dict(message) if isinstance(message, dict) else message for message in state["history"]],
            turns=[dict(turn) for turn in state.get("turns") or []],
        )
        decisions = state.get("_modularity_guard_decisions")
        if isinstance(decisions, dict):
            self.draft["_modularity_guard_decisions"] = dict(decisions)

    def save(self, *, working_dir: str, session_id: str, state: dict[str, Any]) -> bool:
        if state is not self.live:
            raise RuntimeError("Cannot save an approval against a different session")
        draft = self.draft
        changes = {
            key: value for key, value in draft.items()
            if key != "_turn_context" and (key not in self._before or self._before[key] is not value)
        }
        removed = self._before.keys() - draft.keys()
        recovery_record: dict[str, Any] | None = None

        def stage(target: dict[str, Any]) -> None:
            for key in removed:
                target.pop(key, None)
            target.update(changes)

        def stage_snapshot(target: dict[str, Any]) -> None:
            nonlocal recovery_record
            recovery_record = staged_approval_recovery_record(state, draft["_current_turn_uid"], self._owner_id)
            stage(target)
            target[UNSTARTED_APPROVAL] = recovery_record

        def publish() -> None:
            proof = capture_approval_transition(
                state, owner_id=self._owner_id, user_text=draft["user_text"],
            )
            if recovery_record is None:
                raise RuntimeError("Approval publish ran before its snapshot was staged")
            stage(state)
            state[UNSTARTED_APPROVAL] = recovery_record
            bind_approval_transition(state, proof)

        return save_staged_turn(
            working_dir=working_dir, session_id=session_id, state=state,
            staged=stage_snapshot, publish=publish, expected_turn=self._source_turn,
        )

    def record_user(self, session_id: str) -> None:
        record_user(
            session_id, self.draft["user_text"],
            turn_id=self.draft["_current_turn_id"], turn_uid=self.draft["_current_turn_uid"],
        )
