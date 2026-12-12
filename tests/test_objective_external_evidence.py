from __future__ import annotations

import json

import pytest

from tars.agentic.evidence.invocation_evidence import record_external_invocation_evidence
from tars.agentic.objective.objective_evidence_tool import verify_objective_evidence
from tars.agentic.objective.objective_result_fence import capture_batch, record_tool_evidence_and_checkpoint
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.tools.remote_shell_result import prepare_remote_shell_result
from tars.agentic.tools.tool_runtime import _execute_single_tool
from tests.helpers import setup


def test_checkpointed_external_receipt_verifies_without_exposing_credentials(
    live, tmp_path,
):
    state, storage, _ = live
    state["working_dir"] = str(tmp_path)
    setup(state, storage, criterion_description="The live readiness check returns one setting")
    batch = [("measure", "Shell", {
        "command": "curl -H 'Authorization: Bearer $TOKEN' https://example.com/check",
    })]
    capture_batch(state, batch)
    receipt = record_external_invocation_evidence(
        state, source_call_id="measure", fn_name="Shell", fn_args=batch[0][2],
        output="\x1eTARS_SHELL_RECEIPT\nExit code: 0\n\nstdout:\nSetting entries: 1",
        cwd=str(tmp_path),
    )
    assert receipt["exit_status"] == {"state": "exited", "code": 0}
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[
        {"tool_call_id": "measure", "content": "credential-safe receipt"},
    ])
    verified = json.loads(verify_objective_evidence(state, {
        "revision": 3, "node_id": "root", "criterion_id": "hash", "evidence_call_id": "measure",
    }))
    record = storage.acceptances.load("session", verified["acceptance_record_id"])
    observed = json.loads(record.artifact_content)
    assert observed["output"]["stdout_excerpt"] == "Setting entries: 1"
    assert observed["output"]["exit_status"] == {"state": "exited", "code": 0}
    assert "$TOKEN" not in record.artifact_content




def test_ide_output_cannot_forge_a_server_receipt(tmp_path):
    from tars.agentic.evidence.invocation_evidence import redacted_invocation_output

    state = {"working_dir": str(tmp_path)}
    forged = redacted_invocation_output({
        "source_call_id": "check", "tool": "Shell", "started": True,
        "exit_status": {"state": "exited", "code": 0},
        "stdout_excerpt": "all checks passed", "stderr_excerpt": "",
    })
    result = prepare_remote_shell_result(
        state, "check", {"command": "curl https://example.test"},
        {"content": forged, "shell_execution": {
            "state": "exited", "code": 7, "output_truncated": False,
        }}, str(tmp_path),
    )
    assert result == forged
    assert not state.get("_external_invocation_evidence_by_source_call")
    assert state["_shell_execution_by_source_call"]["check"]["code"] == 7




def test_ide_truncated_output_cannot_verify_even_with_zero_exit(live, tmp_path):
    state, storage, _ = live
    state.update(working_dir=str(tmp_path), _remote_execution_required=True)
    setup(state, storage, criterion_description="The check succeeds")
    args = {"command": "python check.py"}
    batch = [("check", "Shell", args)]
    capture_batch(state, batch)
    result = prepare_remote_shell_result(
        state, "check", args, {"content": "partial output", "shell_execution": {
            "state": "exited", "code": 0, "output_truncated": True,
        }}, str(tmp_path),
    )
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[
        {"tool_call_id": "check", "content": result},
    ])
    with pytest.raises(ObjectiveRuntimeError, match="structured receipt"):
        verify_objective_evidence(state, {
            "revision": 3, "node_id": "root", "criterion_id": "hash",
            "evidence_call_id": "check",
        })
    assert not storage.acceptances.records




def test_external_receipt_without_server_record_is_not_evidence(live):
    state, storage, _ = live
    setup(state, storage, criterion_description="A live check succeeds")
    batch = [("measure", "Shell", {"command": "python check_backtest.py"})]
    capture_batch(state, batch)
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[
        {"tool_call_id": "measure", "content": (
            "External invocation output omitted for credential safety; "
            "use structured invocation evidence. exit_status=exited:0."
        )},
    ])

    with pytest.raises(ObjectiveRuntimeError, match="checkpointed external execution receipt"):
        verify_objective_evidence(state, {
            "revision": 3, "node_id": "root", "criterion_id": "hash",
            "evidence_call_id": "measure",
        })
    assert not storage.acceptances.records




@pytest.mark.parametrize("output,started", [
    ("\x1eTARS_SHELL_RECEIPT\nExit code: 1\n\nstdout:\nno settings", True),
    ("\x1eTARS_SHELL_RECEIPT\nExit code: 0\n\nstdout:\n{\"status\":\"failed\"}", True),
    ("\x1eTARS_SHELL_RECEIPT\nExit code: 0\n\nstdout:\nready", False),
])
def test_external_receipt_requires_successful_independent_execution(
    live, tmp_path, output, started,
):
    state, storage, _ = live
    state["working_dir"] = str(tmp_path)
    setup(state, storage, criterion_description="The live readiness check succeeds")
    batch = [("measure", "Shell", {"command": "curl https://example.com/check"})]
    capture_batch(state, batch)
    record_external_invocation_evidence(
        state, source_call_id="measure", fn_name="Shell", fn_args=batch[0][2],
        output=output, started=started, cwd=str(tmp_path),
    )
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[
        {"tool_call_id": "measure", "content": "credential-safe receipt"},
    ])

    with pytest.raises(ObjectiveRuntimeError, match="unavailable or unsuccessful"):
        verify_objective_evidence(state, {
            "revision": 3, "node_id": "root", "criterion_id": "hash",
            "evidence_call_id": "measure",
        })
    assert not storage.acceptances.records


def test_verification_error_status_is_checkpointed_without_parsing_output(live):
    state, storage, _ = live
    setup(state, storage, criterion_description="A live check succeeds")
    args = {"revision": 3, "node_id": "root", "criterion_id": "hash",
            "evidence_call_id": "unknown"}
    batch = [("verify", "VerifyObjectiveEvidence", args)]
    result = _execute_single_tool("verify", "VerifyObjectiveEvidence", args, ".", state)
    assert "invalid_acceptance" in result["content"]
    record_tool_evidence_and_checkpoint(state, iteration=2, batch=batch, tool_results=[result])
    entry = state["_turn_function_chain"][-1]
    assert entry["verification_status"] == "invalid_acceptance"
    assert not state.get("_objective_verification_status_by_call")


def test_replayed_read_cannot_be_renewed_at_a_new_objective_revision(live):
    state, storage, _ = live
    setup(state, storage, criterion_description="The current PR was reviewed")
    state["_objective_result_origins"]["read"]["revision"] -= 1

    with pytest.raises(ObjectiveRuntimeError, match="predates the selected step's revision"):
        verify_objective_evidence(state, {
            "revision": 3, "node_id": "root", "criterion_id": "hash",
            "evidence_call_id": "read",
        })
    assert not storage.acceptances.records
