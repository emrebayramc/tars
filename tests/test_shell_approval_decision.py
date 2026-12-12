import pytest

from tars.execution_approval import approve_pending, clear_approval
from tars.execution_policy import admission, binding_for_state, freeze_pending_approval
from tars.server.repository_context import remote_execution_descriptor
from tests.helpers import remote_state, state_for


@pytest.mark.parametrize("security,ask,decision", [
    ("full", "off", "deny"),
    ("full", "on-miss", "ask"),
    ("full", "always", "ask"),
    ("allowlist", "on-miss", "ask"),
])
def test_model_requested_shell_approval_is_bound_to_exact_call(tmp_path, security, ask, decision):
    state = state_for(tmp_path, security, ask)
    args = {"command": "custom-tool --change remote-state", "approval_required": True}
    assert admission(state, "call", "Shell", args, str(tmp_path))[0] == decision
    if decision == "deny":
        return
    batch = [("call", "Shell", args)]
    state["_pending_batch"] = freeze_pending_approval(state, batch, str(tmp_path))
    state["pending_tool"] = {"id": "call", "name": "Shell", "args": args}
    assert approve_pending(state, user_text="approve")
    assert admission(state, "call", "Shell", args, str(tmp_path))[0] == "allow"
    assert admission(state, "other", "Shell", args, str(tmp_path))[0] == decision
    assert admission(state, "call", "Shell", {
        **args, "command": "other-tool",
    }, str(tmp_path))[0] == "deny"
    clear_approval(state)
    assert admission(state, "call", "Shell", args, str(tmp_path))[0] == decision








@pytest.mark.parametrize("command", [
    "python - <<'PY'\nconnection.execute('DELETE FROM jobs')\nPY",
    "python - <<'PY'\nupload_artifact('query_file', 'write.sql', "
    "b'DELETE FROM users', storage=storage)\nPY",
    "TRUNCATE jobs",
])
def test_approved_shell_descriptor_binds_model_decision_to_exact_command(tmp_path, command):
    state, _, context = remote_state(tmp_path)
    binding_for_state(state).manifests.clear()
    args = {"command": command, "approval_required": True}
    batch = [("call", "Shell", args)]
    state["_pending_batch"] = freeze_pending_approval(state, batch, str(tmp_path))
    state["pending_tool"] = {"id": "call", "name": "Shell", "args": args}
    assert approve_pending(state, user_text="approve")
    assert admission(state, "call", "Shell", args, str(tmp_path), publish=True)[0] == "allow"
    descriptor = remote_execution_descriptor(
        state, "call", context_id=context["context_id"], executor_id="ide-a",
        expires_at=200, now=101,
    )
    assert descriptor is not None
    assert descriptor["args"]["approval_required"] is True
    assert "approved_shell_command" not in descriptor
    clear_approval(state)
    assert remote_execution_descriptor(
        state, "call", context_id=context["context_id"], executor_id="ide-a",
        expires_at=200, now=101,
    ) is None
