from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from tars.agentic.objective.objective_admission import require_objective_control
from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_result_fence import require_delegation
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    AttachEvidence,
    ChangeFocus,
    ChangeSet,
    CreateNode,
    Node,
    Operation,
    Source,
    TransitionNode,
)
from tars.agentic.objective.objective_tool import execute_objective_update
from tars.agentic.subagents import runner
from tars.agentic.subagents.delegated_evidence import capture_delegation
from tests.helpers import focus


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected provider call")

    monkeypatch.setattr("tars.model_provider.responses", forbidden)
    monkeypatch.setattr("tars.model_provider.completion", forbidden)
    monkeypatch.setattr("tars.project.mapper._complete_project_map", forbidden)


def response(data):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(data) if isinstance(data, dict) else data,
                )
            )
        ]
    )


def next_turn(state, uid="next", text="Continue"):
    state["_current_turn_uid"] = uid
    state["_current_turn_id"] = 2
    state["history"].append({"role": "user", "turn_uid": uid, "content": text})


@pytest.mark.parametrize("change", ["turn", "revision", "record"])
def test_transport_refresh_cannot_reauthorize_delegation(live, monkeypatch, change):
    state, storage, _ = live
    delegation = capture_delegation(state, ".", "task", "question")
    child = runner._isolated_subagent_state(state, ".", {}, delegation["_authority"])
    if change == "turn":
        next_turn(state)
    elif change == "revision":
        execute_objective_update(focus(2, "root"), state, "change")
    else:
        state["history"][0]["content"] += " "
    runner._refresh_subagent_transport(child, state)
    with pytest.raises(ObjectiveRuntimeError):
        require_delegation(child)
    with pytest.raises(ObjectiveRuntimeError):
        runner._isolated_subagent_state(state, ".", {}, delegation["_authority"])


def complete_child(state, storage):
    source = Source(turn_id="turn", call_id="complete")
    criteria = [{"id": "done", "description": "verified"}]
    op = Operation(
        session_id="session",
        id="complete-child",
        expected_revision=2,
        source=source,
        action=ChangeSet(
            actions=[
                CreateNode(
                    node=Node(
                        id="child",
                        parent_id="root",
                        outcome="first",
                        criteria=criteria,
                        source=source,
                    )
                ),
                CreateNode(
                    node=Node(
                        id="sibling",
                        parent_id="root",
                        outcome="second",
                        criteria=criteria,
                        source=source,
                    )
                ),
                ChangeFocus(root_id="root", active_node_id="child"),
                AttachEvidence(node_id="child", evidence_id="verified"),
                TransitionNode(
                    node_id="child",
                    status="completed",
                    reason="verified",
                    completion_evidence={"done": ["verified"]},
                ),
            ]
        ),
    )
    storage.runtime("session").commit(
        op,
        ValidationContext(
            source_turn_id="turn",
            source_call_id="complete",
            known_evidence_ids=frozenset({"verified"}),
            accepted_checks=frozenset({("child", "done", "verified")}),
        ),
    )


@pytest.mark.parametrize("mode", ["plan", "investigate"])
def test_control_admission_does_not_enable_read_only_tree_mutation(live, mode):
    state, storage, _ = live
    state["_mode"] = mode
    require_objective_control(state)
    with pytest.raises(ObjectiveRuntimeError, match="read-only"):
        execute_objective_update(focus(2, "root"), state, "focus")


def test_retry_route_requires_session_owner_and_idle_lock(live, monkeypatch):
    from tars.server import routes_session_lifecycle as routes

    state, _, _ = live
    state["user_id"] = "owner"
    ctx = SimpleNamespace(sessions={"session": state}, locks={})
    monkeypatch.setattr(routes, "resolve_user", lambda ctx, request: request.user)
    app = FastAPI()
    routes.register_session_lifecycle_routes(app, ctx)
    route = next(route.endpoint for route in app.routes if route.path.endswith("/objective/retry"))

    class Request:
        def __init__(self, user):
            self.user = user

        async def json(self):
            return {"turn_uid": "turn", "user_text": "improve lift"}

    async def check():
        assert (await route("session", Request("intruder"))).status_code == 403
        lock = ctx.locks["session"] = asyncio.Lock()
        await lock.acquire()
        assert (await route("session", Request("owner"))).status_code == 409
        lock.release()

    asyncio.run(check())


def lifecycle_context(state, storage, tmp_path):
    from tars.server.server_context import ServerContext, attach_session_checkpoint
    from tars.server.session_store import save_session

    state.update(user_id="local", working_dir=str(tmp_path))
    save_session(working_dir=str(tmp_path), session_id="session", state=state)
    ctx = ServerContext(
        working_dir=str(tmp_path), tracer=None, objective_storage=storage,
    )
    ctx.sessions["session"] = state
    attach_session_checkpoint(ctx, "session", state)
    state.pop("_session_checkpoint")  # Avoid background persistence in deterministic races.
    return ctx


def interpretation_retry_route(ctx):
    from tars.server.routes_session_lifecycle import register_session_lifecycle_routes

    app = FastAPI()
    register_session_lifecycle_routes(app, ctx)
    return next(route.endpoint for route in app.routes if route.path.endswith("/objective/retry"))
