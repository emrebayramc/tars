"""Work done in one tool batch is kept when nothing actually invalidated it."""
import hashlib
import os
import subprocess
import sys

import pytest

from tars.agentic.workspace import read_evidence, shell_tools
from tars.agentic.workspace.shell_tools import _login_shell_argv


def _read(path, data, call_id="r1", iteration=1):
    return {
        "name": "Read", "call_id": call_id, "turn_id": 7, "iteration": iteration,
        "read_path": str(path), "read_revision": 0, "read_is_local_file": True,
        "read_file_size": len(data), "read_file_sha256": hashlib.sha256(data).hexdigest(),
        "output": data.decode(),
    }


def _shell(call_id="s1", iteration=1):
    # A Shell whose effect on files TARS cannot classify (may_mutate unknown).
    return {"name": "Shell", "call_id": call_id, "turn_id": 7, "iteration": iteration,
            "may_mutate": True}


def _state(*entries):
    return {"_current_turn_id": 7, "_turn_function_chain": list(entries)}


def test_a_read_stays_current_beside_a_shell_that_left_the_file_alone(tmp_path):
    f = tmp_path / "a.py"
    f.write_bytes(b"x = 1\n")
    state = _state(_read(f, b"x = 1\n"), _shell())
    assert "r1" in read_evidence.current_read_call_ids(state)


def test_a_read_goes_stale_when_a_same_batch_shell_changed_the_file(tmp_path):
    f = tmp_path / "a.py"
    f.write_bytes(b"x = 2\n")  # the shell rewrote it after the read
    state = _state(_read(f, b"x = 1\n"), _shell())
    assert "r1" not in read_evidence.current_read_call_ids(state)


def test_a_read_stays_current_after_a_later_shell_that_left_the_file_alone(tmp_path):
    f = tmp_path / "a.py"
    f.write_bytes(b"x = 1\n")
    state = _state(_read(f, b"x = 1\n"), _shell(iteration=2))
    assert "r1" in read_evidence.current_read_call_ids(state)


def test_the_login_shell_keeps_an_activated_virtualenv_first(tmp_path):
    if os.name == "nt":
        return
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    fake = venv_bin / "python3"
    fake.write_text("#!/bin/sh\necho venv\n")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
    code = ("import subprocess, sys;"
            "from tars.agentic.workspace.shell_tools import _login_shell_argv;"
            "print(subprocess.run(_login_shell_argv('python3'), capture_output=True,"
            " text=True).stdout.strip())")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "venv", out.stderr


def test_login_shell_argv_runs_the_command_in_the_machines_login_shell():
    argv = _login_shell_argv("echo hi")
    if os.name != "nt":
        assert argv[:2] == [shell_tools._login_shell(), "-lc"] and argv[2].endswith("\necho hi")


@pytest.mark.parametrize("present, expected", [
    ({"/bin/zsh", "/bin/bash", "/bin/sh"}, "/bin/zsh"),
    ({"/bin/bash", "/bin/sh"}, "/bin/bash"),
    ({"/bin/sh"}, "/bin/sh"),
    (set(), "/bin/sh"),
])
def test_the_login_shell_falls_back_when_zsh_is_missing(monkeypatch, present, expected):
    monkeypatch.setattr(shell_tools.os, "access", lambda path, mode: path in present)
    shell_tools._login_shell.cache_clear()
    try:
        assert shell_tools._login_shell() == expected
    finally:
        shell_tools._login_shell.cache_clear()


_TOOLS = [
    {"type": "function", "name": "Read", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}},
        "required": ["path"], "additionalProperties": False}},
    {"type": "function", "name": "Grep", "parameters": {
        "type": "object", "properties": {"pattern": {"type": "string"}, "include": {"type": "string"}},
        "required": ["pattern"], "additionalProperties": False}},
    {"type": "function", "name": "Write", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"], "additionalProperties": False}},
]


def test_a_malformed_call_among_reads_rejects_only_itself():
    from tars.agentic.tools.tool_argument_admission import split_invalid_read_batch

    batch = [("c1", "Read", {"path": "a.py"}),
             ("c2", "Grep", {"pattern": "x", "glob": "*.py"}),  # not in the schema
             ("c3", "Read", {"path": "b.py"})]
    rejected, results, runnable = split_invalid_read_batch({}, batch, _TOOLS, "/w")
    assert [c[0] for c in rejected] == ["c2"]
    assert [c[0] for c in runnable] == ["c1", "c3"]
    (result,) = results
    assert result["tool_call_id"] == "c2" and result["argument_validation_failed"]
    assert '"invalid_tool_arguments"' in result["content"] and "glob" in result["content"]


def test_a_batch_that_writes_still_rejects_as_a_whole():
    from tars.agentic.tools.tool_argument_admission import (
        invalid_tool_argument_results,
        split_invalid_read_batch,
    )

    batch = [("c1", "Write", {"path": "a.py", "content": "x"}),
             ("c2", "Grep", {"pattern": "x", "glob": "*.py"})]
    assert split_invalid_read_batch({}, batch, _TOOLS, "/w") is None
    results = invalid_tool_argument_results(batch, _TOOLS, {})
    assert '"batch_not_executed"' in results[0]["content"]


def test_a_valid_batch_is_not_split():
    from tars.agentic.tools.tool_argument_admission import split_invalid_read_batch

    assert split_invalid_read_batch({}, [("c1", "Read", {"path": "a.py"})], _TOOLS, "/w") is None
