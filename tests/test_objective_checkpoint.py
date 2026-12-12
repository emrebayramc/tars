from __future__ import annotations

from unittest.mock import Mock

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContainerClient

from tars.agentic.objective.objective_checkpoint import (
    ObjectiveCheckpointError,
)
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError


def test_recovery_reconstructs_original_turn_and_never_retries_unknown_write(boundary):
    from tars.agentic.objective.objective_storage import ObjectiveStorage
    from tars.server.objective_recovery import resume_objective_session

    runtime, journal, store, blob = boundary
    blob.fail_phase, blob.lose_ack = "attempting", True
    with pytest.raises(ObjectiveCheckpointError):
        runtime.intake("turn", "original")
    state = {
        "session_id": "session", "_current_turn_uid": "later-turn",
        "_objective_storage_provider": lambda: ObjectiveStorage(store, journal),
        "history": [{"role": "user", "turn_uid": "turn", "content": "original"}],
    }
    with pytest.raises(ObjectiveRuntimeError, match="no receipt"):
        resume_objective_session(state)
    store.commit.assert_not_called()

    from tars.agentic.turn import restart_resume
    from tars.server import session_recovery
    from tars.server.server_context import ServerContext

    ctx = ServerContext(working_dir="/workspace", tracer=None)
    ctx.objective_storage = ObjectiveStorage(store, journal)
    state.update({
        "_turn_in_flight": True, "_pending_user_text": "original",
        "_objective_recovery_pending": True, "_tool_calls_pending": [{"calls": []}],
    })
    external_resume = Mock()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(restart_resume, "resume_after_remote_tool_dispatch", external_resume)
        patch.setattr(session_recovery, "_save_session", lambda **_kwargs: None)
        session_recovery._resume_thread_body(ctx, "session", state)
    external_resume.assert_not_called()
    assert state["_turn_in_flight"] is True
    assert state["_pending_user_text"] == "original"
    assert state["_objective_recovery_pending"] is True
    assert state["_tool_calls_pending"] == [{"calls": []}]
    state["history"][0]["content"] = "changed"
    with pytest.raises(ObjectiveRuntimeError, match="mismatched"):
        resume_objective_session(state)


@pytest.mark.parametrize("env", [
    {"TARS_OBJECTIVE_STORAGE_ENABLED": "false",
     "TARS_OBJECTIVE_CONTAINER_URL": "https://account.blob.core.windows.net/trees"},
    {"TARS_OBJECTIVE_CONTAINER_URL": "https://account-secondary.blob.core.windows.net/trees"},
    {"TARS_OBJECTIVE_CONTAINER_URL": "https://account.blob.core.windows.net/trees?sas=secret"},
    {"TARS_OBJECTIVE_STORAGE_ENABLED": "invalid"},
])
def test_storage_configuration_fails_closed(env):
    from tars.agentic.objective.objective_storage import create_objective_storage

    with pytest.raises(ValueError):
        create_objective_storage(env)


def test_storage_checks_container_before_publication(monkeypatch):
    from tars.agentic.objective.objective_storage import create_objective_storage

    credential = Mock()
    container = Mock(url="https://account.blob.core.windows.net/trees", location_mode="primary")
    monkeypatch.setattr("azure.identity.DefaultAzureCredential", lambda: credential)
    monkeypatch.setattr(ContainerClient, "from_container_url", Mock(return_value=container))
    env = {"TARS_OBJECTIVE_CONTAINER_URL": "https://account.blob.core.windows.net/trees"}
    storage = create_objective_storage(env)
    assert storage.store._container.client is container
    container.get_container_properties.assert_called_once_with()
    container.get_container_properties.side_effect = ResourceNotFoundError("missing container")
    with pytest.raises(ResourceNotFoundError):
        create_objective_storage(env)
    container.close.assert_called_once_with()
    credential.close.assert_called_once_with()
