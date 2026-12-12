from __future__ import annotations

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from tars.agentic import subagents
from tars.agentic.subagents import background_delivery, registry
from tars.agentic.subagents.checkpoint import IncompleteTask


@pytest.fixture(autouse=True)
def offline_objectives(monkeypatch):
    monkeypatch.setenv("TARS_OBJECTIVE_STORAGE_ENABLED", "false")
    monkeypatch.delenv("TARS_OBJECTIVE_CONTAINER_URL", raising=False)


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, text=True, capture_output=True,
    ).stdout.strip()


def test_coding_task_uses_explicit_base_and_selected_model(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "test@example.test")
    git(repo, "config", "user.name", "Test")
    (repo / "example.txt").write_text("target\n")
    git(repo, "add", "example.txt")
    git(repo, "commit", "-m", "target")
    target = git(repo, "rev-parse", "HEAD")
    (repo / "example.txt").write_text("unrelated branch\n")
    git(repo, "commit", "-am", "unrelated")
    (repo / "example.txt").write_text("uncommitted user work\n")
    observed = {}

    def run(_prompt, cwd, _state, **kwargs):
        observed.update(
            head=git(cwd, "rev-parse", "HEAD"),
            content=(tmp_path / "repo" / "example.txt").read_text(),
            child_content=(Path(cwd) / "example.txt").read_text(),
            model=kwargs.get("model"),
        )
        return "done"

    monkeypatch.setattr(subagents, "run_general_subagent", run)
    result = subagents.dispatch_task(
        {"subagent_type": "general", "prompt": "implement", "base_ref": target},
        str(repo), {"_session_model": "azure/test-deployment"},
    )

    assert result.endswith("done")
    assert observed == {
        "head": target, "content": "uncommitted user work\n",
        "child_content": "target\n", "model": "azure/test-deployment",
    }


def test_running_background_task_does_not_block_parent_and_delivers_completion(
    tmp_path, monkeypatch,
):
    registry.reset_for_tests()
    monkeypatch.setattr(registry, "_new_output_file", lambda _task_id: tmp_path / "task.log")
    started, release = threading.Event(), threading.Event()

    def run(_path, _cancelled):
        started.set()
        assert release.wait(5)
        return "worker result"

    task = registry.spawn_background("general", "work", run, task_id="bg-test")
    assert started.wait(2)
    state = {"_current_turn_id": 1, "_turn_token": "turn", "_current_user_text": "work"}
    background_delivery.register_background_delivery(state, task.task_id)
    result = []
    parent = threading.Thread(
        target=lambda: result.append(background_delivery.prepare_background_delivery(
            state, replay=False,
        )),
    )
    try:
        parent.start()
        parent.join(1)
        assert not parent.is_alive()
        running = json.loads(result[0].split("\n", 1)[1])[0]
        assert running["status"] == "running"
        background_delivery.accept_background_delivery(
            state, [{"role": "developer", "content": result[0]}],
        )
        assert background_delivery.prepare_background_delivery(state, replay=False) == ""
        release.set()
        assert task.completion_event.wait(2)
        completed = background_delivery.prepare_background_delivery(state, replay=False)
        receipt = json.loads(completed.split("\n", 1)[1])[0]
        assert receipt["status"] == "completed"
        assert receipt["result"] == "worker result"
    finally:
        release.set()
        parent.join(2)
        task.thread.join(2)
        registry.reset_for_tests()


def test_incomplete_coding_task_exposes_its_exact_retained_evidence(monkeypatch):
    transcript = [
        {"role": "user", "content": "implement"},
        {"type": "function_call", "call_id": "call-1", "name": "Read",
         "arguments": '{"path":"file.py"}'},
        {"type": "function_call_output", "call_id": "call-1", "output": "exact evidence"},
    ]
    result = IncompleteTask("incomplete", lambda _decision: "done", 64, transcript=transcript)
    task = registry.BackgroundTask(
        task_id="task-1", subagent_type="general", prompt="implement", output_file=None,
        started_at=0, status="paused", result=result, iterations=64,
    )
    monkeypatch.setattr(registry, "get_task", lambda _task_id: task)

    receipt = registry.await_task("task-1", block_until_ms=0, include_output=False)
    evidence = registry.await_task("task-1", evidence_exchange=1)
    transcript.append({"role": "user", "content": "later"})

    assert receipt["evidence_exchanges"] == 1
    assert evidence["evidence"]["output"] == "exact evidence"
    assert len(result.transcript) == 3


def test_parallel_worker_usage_is_recorded_atomically():
    from tars.agentic.usage._usage import _empty_record, record_usage
    from tars.agentic.usage.usage_state import snapshot_usage_state

    class SlowInt(int):
        def __add__(self, other):
            time.sleep(0.02)
            return int(self) + other

    record = _empty_record()
    record["calls"] = SlowInt(0)
    state = {"_usage": {"test": record}}
    usage = SimpleNamespace(
        input_tokens=10, output_tokens=2, input_tokens_details=None,
        output_tokens_details=None,
    )
    start = threading.Barrier(4)

    def record_call():
        start.wait()
        record_usage(state, model="test", usage=usage)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(record_call) for _ in range(4)]
        for future in futures:
            future.result()
    snapshot = snapshot_usage_state(state)

    assert snapshot["_usage"]["test"]["calls"] == 4
    assert snapshot["_agent_usage"]["test"]["calls"] == 4
    assert len(snapshot["_usage_calls"]) == snapshot["_usage_version"] == 4


def test_usage_snapshots_remain_isolated_when_inspector_links_a_call():
    from tars.agentic.usage._usage import record_usage
    from tars.agentic.usage.usage_call_ledger import link_inspector_call
    from tars.agentic.usage.usage_state import snapshot_usage_for_summary, snapshot_usage_state

    state = {"_current_turn_id": 1, "_context_inspector": [
        {"turn_id": 1, "iteration": 2, "attempt": 1},
    ]}
    usage = SimpleNamespace(
        input_tokens=10, output_tokens=2, input_tokens_details=None,
        output_tokens_details=None,
    )
    call = record_usage(state, model="test", usage=usage)
    summary_snapshot = snapshot_usage_for_summary(state)
    detached_snapshot = snapshot_usage_state(state)
    link_inspector_call(state, call, 2, 1)
    detached_snapshot["_usage_calls"][0]["tariff"]["kind"] = "changed"

    assert "iteration" not in summary_snapshot["_usage_calls"][0]
    assert state["_usage_calls"][0]["iteration"] == 2
    assert state["_usage_calls"][0]["tariff"]["kind"] != "changed"
    assert state["_context_inspector"][0]["call_id"] == call["call_id"]
