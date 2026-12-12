from tars.agentic.tools.remote_shell_result import prepare_remote_shell_result


def test_blocked_local_database_command_uses_typed_nonexecution_receipt(tmp_path):
    state = {}
    output = prepare_remote_shell_result(
        state, "sql-block",
        {"command": "source $HOME/.keys; python - <<'PY'\n"
                    "connection.execute('DELETE FROM jobs')\nPY"},
        {"content": "BLOCKED: exact approval required; no operation executed.",
         "shell_execution": {"state": "not_executed", "code": None,
                             "output_truncated": False}},
        str(tmp_path),
    )
    evidence = state["_external_invocation_evidence_by_source_call"]["sql-block"]
    assert evidence["endpoint"] == "local shell command"
    assert evidence["request_shape"]["method"] == "SHELL"
    assert evidence["started"] is False
    assert evidence["exit_status"] == {"state": "not_executed", "code": None}
    assert "exact approval" in evidence["stdout_excerpt"]
    assert output.startswith("ERROR: Shell output omitted for credential safety;")
    assert "local shell command" in output
