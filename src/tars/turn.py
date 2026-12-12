
import logging
from dataclasses import dataclass
from typing import Any

from tars.agentic.turn.approval_resume import mark_approved_pending_batch
from tars.approved_plan import revoke_approved_plan
from tars.hooks import get_registry
from tars.llm_request_capture import capture_requests, request_capture
from tars.metrics import get_metrics
from tars.runtime_context import turn_resources
from tars.server.repository_context import pin_turn_execution_context
from tars.turn_lifecycle import _capture_knowledge, inject_memory_safe, run_post_turn
from tars.turn_workspace_context import prepare_turn_workspace_context
from tars.utils import normalize
from tars.working_memory import inject_working_memory_snapshot

_log = logging.getLogger("tars.turn")


@dataclass(frozen=True)
class OrchestratorDecision:
    action: str


_DISCONNECT_INTERRUPTED_TEXT = (
    "Your turn was interrupted because the IDE disconnected (most often "
    "a `Reload Window`) and did not reconnect within the grace period. "
    "Resend the same message to retry."
)


def _record_disconnect_interrupted_history(state: dict[str, Any]) -> None:
    """When `watch_for_disconnect` rotates the turn token after the grace
    period expires, the agentic worker raises `TurnSuperseded` and exits
    without writing any assistant content. Without this entry the user reloads
    and sees an empty thread — exactly the silent failure the IDE-reload bug
    used to produce. Writing the message here means the next time the user (or
    `/api/sessions/{id}/watch`) reads history, they get clear feedback instead
    of a dead session.

    Idempotent: only writes if `_disconnect_grace_expired` is set (so normal
    user-initiated supersessions, e.g. cancel button, don't get a misleading
    "IDE disconnected" message) AND no terminal assistant content exists for
    the current turn already.
    """
    from tars.server.chat_state import _now_utc
    from tars.server.turn_journal import finalize_turn, has_terminal_assistant_message

    if not state.pop("_disconnect_grace_expired", False):
        return
    turn_id = state.get("_current_turn_id")
    if isinstance(turn_id, int) and has_terminal_assistant_message(state, turn_id):
        return
    state.setdefault("history", []).append(
        {
            "role": "assistant",
            "content": _DISCONNECT_INTERRUPTED_TEXT,
            "turn_id": turn_id,
            "tag": "system/interrupted",
        }
    )
    finalize_turn(
        state,
        turn_id=turn_id if isinstance(turn_id, int) else None,
        status="interrupted",
        updated_at=_now_utc(),
        assistant_text=_DISCONNECT_INTERRUPTED_TEXT,
        reason="client_disconnected_grace_expired",
    )
    state["assistant_text"] = ""
    state["updated_at"] = _now_utc()
    if isinstance(turn_id, int) and state.get("_running_turn_id") == turn_id:
        state.pop("_running_turn_id", None)


def concise_exception(tb: str) -> str:
    lines = tb.splitlines()
    meaningful: list[str] = []
    for ln in reversed(lines):
        stripped = ln.strip()
        if not stripped:
            continue
        meaningful.insert(0, stripped)
        if stripped.startswith("Traceback "):
            break
        if len(meaningful) >= 6:
            break
    return "\n".join(meaningful) if meaningful else tb[:500]


def exception_summary(tb: str) -> str:
    lines = [ln.strip() for ln in (tb or "").splitlines() if ln.strip()]
    if not lines:
        return "Unexpected error"
    last = lines[-1]
    if last.startswith("Traceback "):
        return "Unexpected error"
    return last


def run_turn(
    state: dict[str, Any], user_text: str, *, expected_turn: tuple[str, str] | None = None,
) -> OrchestratorDecision | None:
    with capture_requests(request_capture(state, "turn")):
        return _run_turn_with_capture(state, user_text, expected_turn=expected_turn)


def _run_turn_with_capture(
    state: dict[str, Any], user_text: str, *, expected_turn: tuple[str, str] | None = None,
) -> OrchestratorDecision | None:
    import time as _time

    from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
    from tars.agentic.objective.objective_storage import record_primary_user_turn
    from tars.agentic.turn.turn_loop import run_agentic_turn
    from tars.server.confirmation import STALE_TOOL_APPROVAL, approval_command_kind

    turn_uid = state.get("_current_turn_uid")
    turn_token = state.get("_turn_token")
    if expected_turn is not None and (turn_uid, turn_token) != expected_turn:
        return OrchestratorDecision(action="respond")

    def run_agent(message: str) -> None:
        if expected_turn is not None:
            run_agentic_turn(state, message, expected_turn_token=expected_turn[1])
        else:
            run_agentic_turn(state, message)

    try:
        tree = record_primary_user_turn(state, user_text)
    except ObjectiveRuntimeError as exc:
        if (state.get("_current_turn_uid") == turn_uid
                and state.get("_turn_token") == turn_token):
            state["_terminal_failure"] = {
                "turn_uid": turn_uid, "turn_token": turn_token,
                "stage": "objective_admission", "kind": exc.status,
            }
        raise
    if tree is not None:
        from tars.agentic.turn.turn_outcome import record_execution_event

        record_execution_event(
            state, "admitted", root_id=tree.focused_root_id or "",
            node_id=tree.active_node_id or "",
        )
    pin_turn_execution_context(state)
    m = get_metrics()
    t0 = _time.monotonic()

    norm = normalize(user_text)

    state["user_text"] = user_text
    state["user_text_norm"] = norm

    progress_lines = state.get("_progress_lines")
    if progress_lines is None:
        progress_lines = []
        state["_progress_lines"] = progress_lines

        def _append_progress(msg: str) -> None:
            if progress_lines and progress_lines[-1] == msg:
                return
            progress_lines.append(msg)

        turn_resources(state).on_progress = _append_progress

    op = turn_resources(state).on_progress
    if callable(op):
        op("Loading workspace context (memory, skills, project map)…")

    hooks = get_registry()
    hooks.emit_event(
        "turn.start",
        state,
        {
            "user_text": user_text,
            "user_text_norm": norm,
        },
    )
    hooks.fire_before_turn(state)

    inject_memory_safe(state, user_text)

    wd = prepare_turn_workspace_context(state)

    inject_working_memory_snapshot(state)

    if (state.get("_current_turn_uid"), state.get("_turn_token")) != (turn_uid, turn_token):
        return OrchestratorDecision(action="respond")

    pending_tool = state.get("pending_tool")
    internal_approval_kind = approval_command_kind(user_text)

    if internal_approval_kind == "plan_cancel":
        state.pop("_pending_plan", None)
        revoke_approved_plan(state)
        state["assistant_text"] = "Cancelled."
        m.inc_turn(success=True)
        m.record_turn_latency(_time.monotonic() - t0)
        run_post_turn(state, user_text, wd, hooks, m, intent="respond")
        return OrchestratorDecision(action="respond")

    if internal_approval_kind == "tool_cancel":
        from tars.agentic.turn.approval_batch_execution import discard_pending_tool_batch
        from tars.agentic.turn.turn_outcome import record_execution_event

        discard_pending_tool_batch(state)
        record_execution_event(state, "runtime_cancelled", status="cancelled")
        state["assistant_text"] = "Cancelled."
        m.inc_turn(success=True)
        m.record_turn_latency(_time.monotonic() - t0)
        run_post_turn(state, user_text, wd, hooks, m, intent="respond")
        return OrchestratorDecision(action="respond")

    if mark_approved_pending_batch(
        state, user_text=user_text, approval_kind=internal_approval_kind
    ):
        _log.info("user approved pending tool: %s", pending_tool.get("name"))
        if expected_turn is None:
            turn_token = state.get("_turn_token")
        run_agent(user_text)
        if turn_token is not None and state.get("_turn_token") != turn_token:
            _log.warning("turn superseded during agentic, skipping finalize")
            _record_disconnect_interrupted_history(state)
            return OrchestratorDecision(action="agentic")
        assistant_text = state.get("assistant_text") or ""
        from tars.agentic.turn.turn_outcome import recorded_outcome

        outcome = recorded_outcome(state)
        m.record_turn_outcome(outcome)
        m.inc_turn(success=outcome == "completed")
        m.record_turn_latency(_time.monotonic() - t0)
        _capture_knowledge(state)
        run_post_turn(state, user_text, wd, hooks, m)
        return OrchestratorDecision(action="agentic")

    if internal_approval_kind == "tool":
        from tars.agentic.turn.approval_batch_execution import discard_pending_tool_batch
        from tars.agentic.turn.turn_outcome import record_execution_event

        discard_pending_tool_batch(state)
        state["assistant_text"] = STALE_TOOL_APPROVAL
        record_execution_event(state, "runtime_blocked", status="blocked")
        m.record_turn_outcome("blocked")
        m.inc_turn(success=False)
        m.record_turn_latency(_time.monotonic() - t0)
        run_post_turn(state, user_text, wd, hooks, m, intent="respond")
        return OrchestratorDecision(action="respond")

    from tars.execution_approval import clear_approval
    from tars.execution_policy import policy_for_state

    if policy_for_state(state).configured:
        clear_approval(state)
        state.pop("_approved_pending_batch", None)
    _log.info("running agentic turn for: %s", (user_text or "")[:120])
    if expected_turn is None:
        turn_token = state.get("_turn_token")
    run_agent(user_text)
    if turn_token is not None and state.get("_turn_token") != turn_token:
        _log.warning("turn superseded during agentic, skipping finalize")
        _record_disconnect_interrupted_history(state)
        return OrchestratorDecision(action="agentic")

    assistant_text = state.get("assistant_text") or ""
    _maybe_prepare_plan_approval(state, assistant_text)
    from tars.agentic.turn.turn_outcome import recorded_outcome

    outcome = recorded_outcome(state)
    m.record_turn_outcome(outcome)
    m.inc_turn(success=outcome == "completed")
    m.record_turn_latency(_time.monotonic() - t0)
    _capture_knowledge(state)
    run_post_turn(state, user_text, wd, hooks, m)
    return OrchestratorDecision(action="agentic")


def _maybe_prepare_plan_approval(state: dict[str, Any], assistant_text: str) -> None:
    if (
        state.get("_mode") == "plan"
        and assistant_text.strip()
        and not assistant_text.lstrip().startswith("ERROR:")
        and not isinstance(state.get("pending_tool"), dict)
    ):
        from tars.server.chat_state import prepare_pending_plan_approval

        prepare_pending_plan_approval(state, assistant_text)
