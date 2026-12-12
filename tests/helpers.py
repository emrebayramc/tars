"""Shared test helpers; import as ``tests.helpers``."""

from __future__ import annotations

from hashlib import sha256
from types import SimpleNamespace

from tars.agentic.objective.objective_acceptance import PREFIX
from tars.agentic.objective.objective_acceptance_store import AcceptanceRecord
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_result_fence import capture_batch, record_tool_evidence_and_checkpoint
from tars.agentic.objective.objective_state import Criterion, Operation, ReviseNode, Revision, Source
from tars.execution_policy import ExecutionPolicy, admission, bind_policy, policy_for_state
from tars.server.repository_context import register_executor_context


def focus(revision, active=None):
    return {
        "expected_revision": revision,
        "actions": [{"kind": "change_focus", "root_id": "root", "active_node_id": active}],
    }


class MemoryAcceptanceStore:
    def __init__(self):
        self.records = {}

    def put(self, record):
        key = (record.session_id, record.id)
        prior = self.records.setdefault(key, record.model_dump_json())
        assert prior == record.model_dump_json()
        return record.id

    def load(self, sid, record_id):
        raw = self.records.get((sid, record_id))
        return AcceptanceRecord.model_validate_json(raw) if raw else None


def setup(state, storage, *, output="verified report", criterion_description=None,
          extra_criteria=()):
    tree = storage.store.load("session")
    storage.runtime("session").commit(Operation(
        session_id="session", id="criterion", expected_revision=tree.revision,
        source=Source(turn_id="turn"), action=ReviseNode(revision=Revision(
            node_id="root", outcome="verify read output",
            criteria=[Criterion(
                id="hash", description=(
                    criterion_description or PREFIX + sha256(output.encode()).hexdigest()
                ),
            ), *extra_criteria],
            constraints=[],
        )),
    ), ValidationContext(source_turn_id="turn", authorized_user_turn_ids=frozenset({"turn"})))
    storage.acceptances = MemoryAcceptanceStore()
    batch = [("read", "Read", {"path": "report"})]
    capture_batch(state, batch)
    result = {"role": "tool", "tool_call_id": "read", "content": output}
    record_tool_evidence_and_checkpoint(state, iteration=1, batch=batch, tool_results=[result])
    return {
        "expected_revision": 3,
        "actions": [{"kind": "complete_node", "node_id": "root", "reason": "digest verified",
                     "acceptance_record_ids": result.get("acceptance_record_ids", [])}],
    }


def state_for(root, security="allowlist", ask="on-miss"):
    state = {
        "working_dir": str(root),
        "session_id": "session-owned",
        "user_id": "owner",
        "_current_turn_id": 7,
        "_current_turn_uid": "source-original",
        "_turn_working_dir": str(root),
        "repository_id": "repo:test",
        "_turn_repository_id": "repo:test",
        "_turn_token": "epoch-token",
    }
    bind_policy(state, ExecutionPolicy(True, security, ask))
    return state


def remote_state(tmp_path, now=100):
    state = state_for(tmp_path)
    state["_remote_execution_required"] = True
    ctx = SimpleNamespace(sessions={"session-owned": state})
    context = register_executor_context(
        ctx,
        state,
        owner_id="owner",
        session_id="session-owned",
        visible_session_id="session-owned",
        executor_id="ide-a",
        repository_id="repo:test",
        local_root="/ide/actual",
        local_cwd="/ide/actual",
        capability="tars-execution-v1",
        policy_revision=policy_for_state(state).revision,
        now=now,
    )
    args = {"command": "head -n 2 file"}
    assert (
        admission(state, "call-original", "Shell", args, str(tmp_path), publish=True)[0] == "allow"
    )
    state["_tool_calls_pending"] = [[{"call_id": "call-original", "name": "Shell", "args": args}]]
    return state, ctx, context
