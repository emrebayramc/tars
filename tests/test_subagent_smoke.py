from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from tars.agentic import subagents
from tars.agentic.subagents.replay_context import model_context, retrieve_evidence


def _repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for arguments in (
        ("init",), ("config", "user.email", "tars@example.test"),
        ("config", "user.name", "TARS"),
    ):
        subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n")
    for arguments in (("add", "README.md"), ("commit", "-m", "initial")):
        subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True)
    return repo


def test_bounded_replay_retains_exact_tool_evidence() -> None:
    output = "evidence" * 8_000
    transcript = [
        {"role": "user", "content": "work"},
        {"type": "function_call", "call_id": "call-1", "name": "Read", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call-1", "output": output},
    ]

    exact = json.loads(retrieve_evidence(transcript, {"exchange": 1, "start": 40_000}))

    assert exact["total_chars"] == len(output)
    assert exact["output"] == output[40_000:52_000]


def test_older_exchanges_remain_discoverable_without_synthesis(monkeypatch) -> None:
    monkeypatch.setenv("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
    monkeypatch.delenv("TARS_OBJECTIVE_CONTAINER_URL", raising=False)
    transcript = [{"role": "user", "content": "inspect the findings"}]
    for exchange in range(1, 11):
        transcript.extend([
            {"type": "function_call", "call_id": f"call-{exchange}", "name": "Read",
             "arguments": json.dumps({"path": f"file-{exchange}"})},
            {"type": "function_call_output", "call_id": f"call-{exchange}",
             "output": f"finding-{exchange}:" + "x" * 4000},
        ])

    context = model_context(
        transcript,
        {"_task_list": {"follow-up": {"content": "verify finding-1", "status": "in_progress"}}},
        "", 10, None,
    )
    first_and_latest = json.loads(context[1]["content"].split("First and latest index: ")[1])
    older = json.loads(retrieve_evidence(transcript, {"start_exchange": 5}))
    exact = json.loads(retrieve_evidence(transcript, {"exchange": 1}))

    assert first_and_latest[0]["exchange"] == 1
    assert first_and_latest[0]["output_preview"].startswith("finding-1:")
    assert older["exchanges"][0]["exchange"] == 5
    assert older["exchanges"][0]["arguments_preview"] == '{"path": "file-5"}'
    assert exact["output"].startswith("finding-1:")
    assert "verify finding-1" in context[-1]["content"]
    assert len(json.dumps(context, ensure_ascii=False)) <= 32_000


def test_long_arguments_can_be_retrieved_in_exact_ranges(monkeypatch) -> None:
    monkeypatch.setenv("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
    monkeypatch.delenv("TARS_OBJECTIVE_CONTAINER_URL", raising=False)
    marker = "EXACT_ARGUMENT_MIDDLE"
    arguments = "a" * 42_000 + marker + "b" * 15_000
    transcript = [
        {"role": "user", "content": "review the arguments"},
        {"type": "function_call", "call_id": "call-1", "name": "Write",
         "arguments": arguments},
        {"type": "function_call_output", "call_id": "call-1", "output": "done"},
    ]
    response = retrieve_evidence(
        transcript, {"exchange": 1, "field": "arguments", "start": 40_000},
    )
    transcript.extend([
        {"type": "function_call", "call_id": "call-2", "name": "SubagentEvidence",
         "arguments": '{"exchange":1,"field":"arguments","start":40000}'},
        {"type": "function_call_output", "call_id": "call-2", "output": response},
    ])

    context = model_context(transcript, {}, "", 2, None)

    assert marker in json.loads(response)["arguments"]
    assert marker in context[-2]["output"]
    assert len(json.dumps(context, ensure_ascii=False)) <= 32_000


def test_nested_escaping_keeps_catalog_and_exact_evidence_bounded(monkeypatch) -> None:
    monkeypatch.setenv("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
    monkeypatch.delenv("TARS_OBJECTIVE_CONTAINER_URL", raising=False)
    transcript = [{"role": "user", "content": "task " + "p" * 760}]
    for exchange in range(1, 43):
        transcript.extend([
            {"type": "function_call", "call_id": f"call-{exchange}", "name": "Read",
             "arguments": "\\" * 100},
            {"type": "function_call_output", "call_id": f"call-{exchange}",
             "output": "\\" * 50_000},
        ])
    response = retrieve_evidence(transcript, {"exchange": 16})
    transcript.extend([
        {"type": "function_call", "call_id": "requested", "name": "SubagentEvidence",
         "arguments": "{}"},
        {"type": "function_call_output", "call_id": "requested", "output": response},
    ])

    context = model_context(transcript, {"_last_batch_start_exchange": 43}, "", 43, None)

    assert any(entry.get("output") == response for entry in context)
    assert len(json.dumps(context, ensure_ascii=False)) <= 32_000


def test_requested_evidence_survives_a_later_tool_call_in_the_same_batch(monkeypatch) -> None:
    monkeypatch.setenv("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
    monkeypatch.delenv("TARS_OBJECTIVE_CONTAINER_URL", raising=False)
    marker = "BATCHED_EVIDENCE_MIDDLE"
    transcript = [
        {"role": "user", "content": "inspect the result"},
        {"type": "function_call", "call_id": "call-1", "name": "Read", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call-1",
         "output": "a" * 6000 + marker + "b" * 44_000},
    ]
    response = retrieve_evidence(transcript, {"exchange": 1, "length": 12_000})
    transcript.extend([
        {"type": "function_call", "call_id": "call-2", "name": "SubagentEvidence",
         "arguments": '{"exchange":1,"length":12000}'},
        {"type": "function_call_output", "call_id": "call-2", "output": response},
        {"type": "function_call", "call_id": "call-3", "name": "Read", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call-3", "output": "later result"},
    ])

    context = model_context(transcript, {}, "", 2, None)

    assert marker in str(context)
    assert context[-2]["output"] == "later result"
    assert len(json.dumps(context, ensure_ascii=False)) <= 32_000


def test_shell_task_uses_an_isolated_worktree(tmp_path: Path, monkeypatch) -> None:
    repo = _repository(tmp_path)
    original_branch = subprocess.run(
        ["git", "-C", str(repo), "branch", "--show-current"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    workspaces: list[str] = []

    def edit_in_worktree(_prompt, cwd, _state, **_kwargs):
        workspaces.append(cwd)
        (Path(cwd) / "README.md").write_text("# child edit\n")
        return "completed"

    monkeypatch.setattr(
        subagents, "run_shell_subagent",
        edit_in_worktree,
    )

    result = subagents.dispatch_task(
        {"subagent_type": "shell", "prompt": "edit readme"}, str(repo),
    )

    assert result.endswith("completed")
    assert "Isolated worktree:" in result
    assert len(workspaces) == 1
    worktree = Path(workspaces[0])
    assert worktree != repo
    branch = subprocess.run(
        ["git", "-C", str(worktree), "branch", "--show-current"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    try:
        assert branch.startswith("tars/task-")
        assert branch != original_branch
        assert subprocess.run(
            ["git", "-C", str(repo), "branch", "--show-current"],
            check=True, capture_output=True, text=True,
        ).stdout.strip() == original_branch
        assert (worktree / "README.md").read_text() == "# child edit\n"
        assert (repo / "README.md").read_text() == "# test\n"
        assert worktree.exists()
    finally:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "branch", "-D", branch],
            check=True, capture_output=True,
        )
        shutil.rmtree(worktree.parent)
