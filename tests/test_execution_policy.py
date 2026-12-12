from __future__ import annotations

import json

import pytest

from tars.execution_approval import approve_pending
from tars.execution_policy import (
    admission,
    binding_for_state,
    compile_readonly,
    freeze_pending_approval,
    parse_policy,
)
from tests.helpers import state_for


@pytest.mark.parametrize(
    "security,ask,read,mutation",
    [
        ("deny", "off", "deny", "deny"),
        ("deny", "always", "deny", "deny"),
        ("allowlist", "off", "allow", "deny"),
        ("allowlist", "on-miss", "allow", "ask"),
        ("allowlist", "always", "ask", "ask"),
        ("full", "off", "allow", "allow"),
        ("full", "on-miss", "allow", "allow"),
        ("full", "always", "ask", "ask"),
    ],
)
def test_matrix(tmp_path, security, ask, read, mutation):
    state = state_for(tmp_path, security, ask)
    assert admission(state, "read", "Shell", {"command": "pwd"}, str(tmp_path))[0] == read
    assert (
        admission(state, "write", "Shell", {"command": "touch changed"}, str(tmp_path))[0]
        == mutation
    )


def test_pinned_pr_reads_are_readonly_under_operator_policy(tmp_path):
    state = state_for(tmp_path, security="allowlist", ask="off")
    args = {
        "pr": "https://github.com/acme/widgets/pull/42",
        "revision": "a" * 40,
        "path": "src/loader.js",
        "start_line": 1,
        "end_line": 50,
    }
    assert admission(state, "file", "GetPullRequestFile", args, str(tmp_path))[0] == "allow"
    assert admission(state, "snapshot", "GetPullRequestSnapshot", {
        "pr": args["pr"],
    }, str(tmp_path))[0] == "allow"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "null",
        "[]",
        "true",
        "{}",
        '{"security":"deny"}',
        '{"security":"full","ask":"off","extra":1}',
        '{"security":"full","security":"deny","ask":"off"}',
        '{"secur\\u0069ty":"full","ask":"off"}',
        '{"security":"fu\\u006cl","ask":"off"}',
        '{"security":true,"ask":"off"}',
        '{"security":[],"ask":"off"}',
    ],
)
def test_invalid_explicit_fails_closed(raw):
    policy = parse_policy(raw)
    assert policy.configured and policy.security == "deny" and policy.invalid






@pytest.mark.parametrize(
    "command",
    [
        "pwd; touch evil",
        "pwd && ls",
        "pwd > out",
        "pwd | cat",
        "pwd $(touch evil)",
        "pwd `touch evil`",
        "python -c pass",
        "zsh -lc pwd",
        "env pwd",
        "ls --color",
        "ls -R",
        "ls ..",
        "tail -f log",
        "head -n 201 log",
        "head -n 2 /etc/passwd",
        "git -c core.fsmonitor=evil status --short",
        "git diff --textconv",
        "git log --format=evil",
        "git status --porcelain=v2",
        "ls *",
        "ls '\\x'",
        "A=1 pwd",
        "pwd\nls",
    ],
)
def test_positive_grammar_never_admits_unknown_tokens(tmp_path, command):
    assert compile_readonly(command, str(tmp_path), str(tmp_path)) is None










def pending(state, root):
    batch = [("original-call", "Shell", {"command": "touch approved", "timeout_seconds": 300})]
    state["_pending_batch"] = freeze_pending_approval(state, batch, str(root))
    state["pending_tool"] = {"id": "original-call", "name": "Shell", "args": batch[0][2]}
    return batch




@pytest.mark.parametrize("tamper", ["args", "id", "cwd", "epoch", "uid", "token", "environment"])
def test_pending_tamper_invalidates_approval(tmp_path, tamper):
    state = state_for(tmp_path)
    pending(state, tmp_path)
    if tamper == "args":
        state["_pending_batch"][0][2]["command"] = "touch changed"
    elif tamper == "id":
        state["_pending_batch"][0] = ("different", "Shell", state["_pending_batch"][0][2])
    elif tamper == "cwd":
        binding_for_state(state).root = str(tmp_path / "different")
    elif tamper == "epoch":
        state["_current_turn_id"] = 12
    elif tamper == "uid":
        state["_current_turn_uid"] = "different"
    elif tamper == "token":
        state["_turn_token"] = "changed"
    else:
        state["_pending_batch"][0][2]["env"] = {"SECRET": "never-persist"}
    assert not approve_pending(state, user_text="yes")






def test_startup_capture_precedes_heavy_imports():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "tars"
    for path, heavy in [
        (root / "cli.py", "tars.text_mode"),
        (root / "server/server.py", "tars.agentic.usage._usage"),
        (root / "server/server_factory.py", "tars.server.server_logging"),
        (root / "server/app_setup.py", "tars.channels.manager"),
    ]:
        imports = [
            node.module
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.ImportFrom)
        ]
        assert imports.index("tars.execution_policy") < imports.index(heavy)




def test_runtime_approval_does_not_persist_secret_environment(tmp_path):
    state = state_for(tmp_path)
    pending(state, tmp_path)
    serialized = json.dumps({key: value for key, value in state.items() if not callable(value)})
    assert "GIT_CONFIG_GLOBAL" not in serialized
    assert "approved" not in json.dumps(binding_for_state(state).policy.metadata())




def test_already_published_id_cannot_rebind_approval_epoch(tmp_path):
    state = state_for(tmp_path, "full", "off")
    args = {"command": "touch approved", "timeout_seconds": 300}
    assert (
        admission(state, "original-call", "Shell", args, str(tmp_path), publish=True)[0] == "allow"
    )
    pending(state, tmp_path)
    state.update(_current_turn_id=8, _current_turn_uid="approval-source", user_text="yes")
    assert approve_pending(state, user_text="yes")
    assert admission(state, "original-call", "Shell", args, str(tmp_path))[0] == "deny"
