from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tars.agentic.context import session_summary
from tars.server.routes_session_lifecycle import register_session_lifecycle_routes
from tars.server.server import make_app
from tars.server.server_context import ServerContext, get_or_create_state
from tars.server.session_store import load_session, save_session


def test_fork_is_independent_and_does_not_reuse_provider_chain(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    context = ServerContext(working_dir=str(tmp_path), tracer=None)
    source_id, source, _ = get_or_create_state(
        context, sid=None, workspace_dir=str(workspace),
    )
    source.update(
        title="Investigate regression",
        history=[{"role": "user", "content": "trace the failure"}],
        turns=[{"id": 1, "status": "completed"}],
        _session_model="openai/gpt-5",
        _response_chaining={"candidate_response_id": "source-response"},
    )
    save_session(working_dir=str(tmp_path), session_id=source_id, state=source)
    context.sessions.pop(source_id)
    context.locks.pop(source_id)
    app = FastAPI()
    register_session_lifecycle_routes(app, context)

    response = TestClient(app).post(
        f"/api/sessions/{source_id}/fork", json={"workspace_dir": str(workspace)},
    )

    assert response.status_code == 200
    fork_id = response.json()["session_id"]
    assert fork_id != source_id
    fork = load_session(working_dir=str(tmp_path), session_id=fork_id)
    assert fork["history"] == source["history"]
    assert fork["history"] is not source["history"]
    assert "_response_chaining" not in fork
    fork["history"].append({"role": "user", "content": "fork-only"})
    save_session(working_dir=str(tmp_path), session_id=fork_id, state=fork)
    assert load_session(working_dir=str(tmp_path), session_id=source_id)["history"] == source["history"]
    assert load_session(working_dir=str(tmp_path), session_id=fork_id)["history"][-1]["content"] == "fork-only"


def test_rename_rejects_a_session_owned_by_another_workspace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TARS_UI_SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.delenv("TARS_USER_KEYS", raising=False)
    monkeypatch.delenv("TARS_API_KEY", raising=False)
    repo = tmp_path / "repo"
    other_repo = tmp_path / "other-repo"
    repo.mkdir()
    other_repo.mkdir()
    client = TestClient(
        make_app(working_dir=str(tmp_path)), base_url="http://127.0.0.1",
    )
    session_id = "3f1c9d2e-0000-4000-8000-000000000003"
    created = client.patch(
        f"/api/sessions/{session_id}/title",
        json={"title": "Original", "workspace_dir": str(repo)},
    )
    assert created.status_code == 200

    rejected = client.patch(
        f"/api/sessions/{session_id}/title",
        json={"title": "Hijacked", "workspace_dir": str(other_repo)},
    )

    assert rejected.status_code == 403


def test_summary_uses_latest_user_directive_instead_of_stale_context(monkeypatch) -> None:
    def completion(**_kwargs):
        content = (
            "CURRENT_TASK: Fix staging routing.\n"
            "PRIOR_TASKS: review the PR\n"
            'LATEST_USER_DIRECTIVES: "review it"\n'
            "PROGRESS: none yet\n"
            "CARRIED_STATE: none\n"
            "CORRECTIONS: none\n"
            "ERRORS: none\n"
            "DECISIONS: none"
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=content), finish_reason="stop",
            )],
            usage=None,
        )

    monkeypatch.setattr(session_summary.model_provider, "completion", completion)
    monkeypatch.setattr(session_summary, "_model_light", lambda: "test-model")
    state = {"history": [
        {"role": "user", "content": "review it"},
        {"role": "user", "content": "Fix staging routing"},
    ]}

    assert session_summary._run_session_summary_update(state, state["history"], 0)
    assert 'LATEST_USER_DIRECTIVES: "Fix staging routing"' in state["_session_summary"]
    assert 'LATEST_USER_DIRECTIVES: "review it"' not in state["_session_summary"]

    accepted_summary = state["_session_summary"]
    state["_canonical_state_revision"] = 1

    def stale_completion(**_kwargs):
        state["_canonical_state_revision"] = 2
        return completion(**_kwargs)

    monkeypatch.setattr(session_summary.model_provider, "completion", stale_completion)
    assert not session_summary._run_session_summary_update(state, state["history"], 0)
    assert state["_session_summary"] == accepted_summary
