from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from typing import Any

from tars.agentic.model.model_catalog import default_model
from tars.logging_context import bind_logging_context
from tars.project.context_snapshot import CONTEXT_PATH, SNAPSHOT_KEY
from tars.project.guidance_snapshot import (
    GUIDANCE_PATHS,
    GUIDANCE_SNAPSHOT_KEY,
    reconcile_guidance_snapshot,
)
from tars.server.agent_turns import active_agent_turn_end as _active_agent_turn_end
from tars.server.agent_turns import format_server_busy_message as _format_server_busy_message
from tars.server.agent_turns import snapshot_active_agent_turns as _snapshot_active_agent_turns
from tars.server.agent_turns import try_active_agent_turn_begin as _try_active_agent_turn_begin
from tars.server.approval_admission_recovery import unstarted_approval_uid
from tars.server.async_session_io import persist_session
from tars.server.chat_state import _append_assistant
from tars.server.remote_tool_inbox import (
    RemoteToolWaitCancelledError,
    clear_result_broker,
    remote_tool_dispatch_allowed,
)
from tars.server.remote_tool_inbox_state import abandon_remote_tool_wait
from tars.server.repository_context import pin_turn_execution_context
from tars.server.session_list_channel import publish as publish_session_list_change
from tars.server.session_listing import invalidate_session_list_cache
from tars.server.session_store import save_session as _save_session
from tars.server.stream_state import (
    _emit_progress_line,
    _handle_transport_interruption,
    _is_transport_disconnect_exc,
    _turn_has_meaningful_progress,
)
from tars.skills.loader import _is_project_skill_relpath
from tars.turn_steering import steering_lock

_log = logging.getLogger("tars.server")

_MAX_WORKSPACE_FILE_BYTES = 64 * 1024
_MAX_WORKSPACE_PAYLOAD_BYTES = 512 * 1024
_MAX_LOCAL_PROJECT_SKILLS_BYTES = 256 * 1024
_ALLOWED_WORKSPACE_PREFIXES = (".tars/",)
_ALLOWED_WORKSPACE_ROOT_FILES = {
    "AGENTS.md",
    "__file_tree__",
    SNAPSHOT_KEY,
    GUIDANCE_SNAPSHOT_KEY,
}


def _normalize_client_relpath(raw_path: str) -> str:
    norm = raw_path.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _apply_local_project_skills(state: dict[str, Any], raw: str) -> None:
    """Apply project skills read fresh from the IDE workspace this request only.

    These are not persisted in session JSON — the client's local
    `.tars/skills/*.md` files remain the source of truth.
    """
    state.pop("_local_project_skills", None)
    if not raw or not raw.strip():
        return
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        _log.warning("local_project_skills: invalid JSON, ignoring (%s)", exc)
        return
    if not isinstance(payload, dict):
        _log.warning(
            "local_project_skills: expected object, got %s",
            type(payload).__name__,
        )
        return
    cleaned: dict[str, str] = {}
    total = 0
    for raw_path, raw_content in payload.items():
        if not isinstance(raw_path, str) or not isinstance(raw_content, str):
            continue
        norm = _normalize_client_relpath(raw_path)
        if not _is_project_skill_relpath(norm):
            continue
        snippet = raw_content[:_MAX_WORKSPACE_FILE_BYTES]
        total += len(snippet)
        if total > _MAX_LOCAL_PROJECT_SKILLS_BYTES:
            _log.warning(
                "local_project_skills: payload exceeded %d bytes, truncating",
                _MAX_LOCAL_PROJECT_SKILLS_BYTES,
            )
            break
        cleaned[norm] = snippet
    if cleaned:
        state["_local_project_skills"] = cleaned
        _log.info(
            "local_project_skills: received %d skill file(s) (%d bytes) from client",
            len(cleaned),
            total,
        )


def _apply_workspace_context(state: dict[str, Any], raw: str) -> None:
    if not raw or not raw.strip():
        return
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        _log.warning("workspace_context: invalid JSON, ignoring (%s)", exc)
        return
    if not isinstance(payload, dict):
        _log.warning("workspace_context: expected object, got %s", type(payload).__name__)
        return
    payload = {
        _normalize_client_relpath(key): value for key, value in payload.items()
        if isinstance(key, str)
    }
    cleaned: dict[str, str] = {}
    metadata = payload.get(GUIDANCE_SNAPSHOT_KEY)
    total = len(metadata.encode("utf-8")) if isinstance(metadata, str) else 0
    for norm, raw_content in payload.items():
        if norm == GUIDANCE_SNAPSHOT_KEY or not isinstance(raw_content, str):
            continue
        if "/" in norm:
            if not any(norm.startswith(prefix) for prefix in _ALLOWED_WORKSPACE_PREFIXES):
                continue
        else:
            if norm not in _ALLOWED_WORKSPACE_ROOT_FILES:
                continue
        complete_source = norm == CONTEXT_PATH or (
            norm in GUIDANCE_PATHS and GUIDANCE_SNAPSHOT_KEY in payload
        )
        snippet = raw_content if complete_source else raw_content[:_MAX_WORKSPACE_FILE_BYTES]
        total += len(snippet.encode("utf-8"))
        if total > _MAX_WORKSPACE_PAYLOAD_BYTES:
            if norm in {CONTEXT_PATH, SNAPSHOT_KEY}:
                cleaned[SNAPSHOT_KEY] = json.dumps({
                    "version": 1, "state": "unavailable",
                    "error": "Project context exceeds the workspace snapshot byte budget",
                })
            _log.warning(
                "workspace_context: payload exceeded %d bytes, truncating",
                _MAX_WORKSPACE_PAYLOAD_BYTES,
            )
            break
        cleaned[norm] = snippet
    unavailable = reconcile_guidance_snapshot(
        payload, cleaned, state.get("_workspace_guidance_unavailable"),
    )
    if cleaned or GUIDANCE_SNAPSHOT_KEY in payload or GUIDANCE_PATHS.intersection(payload):
        state["_workspace_files"] = cleaned
        state["_workspace_guidance_unavailable"] = unavailable
        _log.info("workspace_context: stored %d files (%d bytes)", len(cleaned), total)


def _generate_title(
    history: list[dict], capture=None, state: dict[str, Any] | None = None,
    turn_id: int | None = None,
) -> str:
    from tars import model_provider

    user_msgs = [message["content"] for message in history if message.get("role") == "user"]
    assistant_msgs = [
        message["content"] for message in history if message.get("role") == "assistant"
    ]
    if not user_msgs:
        return "Untitled"
    snippet = user_msgs[0][:500]
    if assistant_msgs:
        snippet += "\n\nAssistant: " + assistant_msgs[0][:500]
    azure_kwargs: dict[str, str] = {}
    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    api_base = os.environ.get("AZURE_OPENAI_ENDPOINT")
    api_version = os.environ.get("AZURE_OPENAI_API_VERSION")
    model = os.environ.get("TARS_TITLE_MODEL") or default_model()
    if model.startswith("azure/") and api_key and api_base and api_version:
        azure_kwargs = {"api_key": api_key, "api_base": api_base, "api_version": api_version}
    prompt = (
        "Generate a short title (max 6 words) for this conversation. "
        "Return ONLY the title text, nothing else.\n\n---\n"
        f"{snippet}\n---"
    )
    resp = model_provider.completion(
        request_capture=capture,
        model=model,
        messages=[{"role": "user", "content": prompt}],
        drop_params=True,
        **azure_kwargs,
    )
    if state is not None:
        from tars.agentic.usage._usage import record_usage

        record_usage(
            state, model=model, usage=getattr(resp, "usage", None),
            category="auxiliary", turn_id=turn_id,
        )
    raw = resp.choices[0].message.content
    title = (raw or "").strip().strip('"').strip("'").splitlines()[0].strip()
    return title[:80] if title else "Untitled"


def _schedule_title_generation(
    *,
    loop: asyncio.AbstractEventLoop,
    lock: asyncio.Lock,
    working_dir: str,
    session_id: str,
    state: dict[str, Any],
    on_update: Callable[[], None],
) -> bool:
    running = state.get("_title_task")
    if state.get("title_generated") or (running is not None and not running.done()):
        return False
    history = state.get("history", [])
    if len(history) < 2:
        return False

    # Saved with the session, so a title that a restart cut off is requested again.
    state["_title_pending"] = True
    history_snapshot = list(history)
    turn_id = state.get("_current_turn_id")
    from tars.llm_request_capture import request_capture

    capture = request_capture(state, "session_title")

    async def _runner() -> str | None:
        try:
            title = await loop.run_in_executor(
                None, _generate_title, history_snapshot, capture, state, turn_id,
            )
        except Exception:
            _log.exception("title generation failed for session %s", session_id)
            async with lock:
                state.pop("_title_pending", None)
                await persist_session(_save_session, working_dir, session_id, state)
            return None

        async with lock:
            state.pop("_title_pending", None)
            if state.get("title_generated"):
                return None
            state["title"] = title
            state["title_generated"] = True
            await persist_session(_save_session, working_dir, session_id, state)
            invalidate_session_list_cache()
            on_update()
            publish_session_list_change(session_id)
            return title

    state["_title_task"] = loop.create_task(_runner())
    return True


def _same_turn_scope(state: dict[str, Any], turn_id: Any, turn_token: Any) -> bool:
    if not remote_tool_dispatch_allowed(state):
        return False
    if turn_id is not None and state.get("_current_turn_id") != turn_id:
        return False
    if turn_token and state.get("_turn_token") != turn_token:
        return False
    return True


class _TurnCapacityError(Exception):
    pass


def _run_turn(
    state: dict[str, Any], user_text: str, slot: str | None = None,
    *, expected_turn: tuple[str, str] | None = None, allow_executor_reconnect: bool = False,
) -> None:
    from tars.server.turn_journal import has_terminal_assistant_message
    from tars.turn import run_turn

    with steering_lock(state):
        turn_id = state.get("_current_turn_id")
        observed_turn = (state.get("_current_turn_uid"), state.get("_turn_token"))
        if expected_turn is not None:
            if observed_turn != expected_turn or state.get("_running_turn_id") != turn_id:
                return
            state.pop("_terminal_persistence_error", None)
            state["_turn_completion_pending"] = True
        state.pop("_error_logged_to_history", None)
        turn_token = observed_turn[1]
        pin_turn_execution_context(state)
        if expected_turn is not None and not _same_turn_scope(state, turn_id, turn_token):
            raise RuntimeError("Turn execution is unavailable for this session. No tools were started.")
        slot = slot or _try_active_agent_turn_begin()
        if not slot:
            active_turns = _snapshot_active_agent_turns()
            raise _TurnCapacityError(_format_server_busy_message(active_turns))
        state.setdefault("_active_turn_slots", []).append(slot)
        # Keep the original input and the in-flight marker for crash recovery.
        state["_turn_in_flight"] = True
        state["_pending_user_text"] = user_text
        checkpoint = state.get("_session_checkpoint")
    suspended = False
    try:
        if unstarted_approval_uid(state) == observed_turn[0] and observed_turn[0] is not None:
            with steering_lock(state):
                if not _same_turn_scope(state, turn_id, turn_token):
                    return
                if callable(checkpoint):
                    checkpoint()
                if unstarted_approval_uid(state) is not None:
                    raise RuntimeError("Approval startup could not be saved. No tools were started.")
        elif callable(checkpoint):
            checkpoint()
        with bind_logging_context(
            session_id=state.get("session_id") or state.get("id"),
            turn_id=state.get("_current_turn_id"),
        ):
            from tars.agentic.tools.remote_tool_bridge import (
                RemoteToolResultsDeadlineExceededError,
                remote_tool_timeout_interruption_message,
            )
            from tars.server.stream_state import _record_interrupted_turn

            retry_transport_once = True
            while True:
                try:
                    decision = (
                        run_turn(state, user_text, expected_turn=expected_turn)
                        if expected_turn is not None else run_turn(state, user_text)
                    )
                    break
                except RemoteToolResultsDeadlineExceededError as exc:
                    with steering_lock(state):
                        if not _same_turn_scope(state, turn_id, turn_token):
                            return
                        _log.warning(
                            "_run_turn: remote tool wait interrupted for turn %r: %s",
                            turn_id,
                            exc,
                        )
                        from tars.agentic.tools.remote_tool_recovery import record_recovered_tool_results

                        record_recovered_tool_results(state, exc.partial_results, user_text)
                        if (allow_executor_reconnect and exc.classification == "no_execution_receipt"
                                and state.get("_tool_calls_pending")):
                            from tars.server.restart_resume_recovery import suspend_remote_tool_resume

                            suspend_remote_tool_resume(state, detail=str(exc))
                            suspended = True
                            return
                        if not abandon_remote_tool_wait(state, exc.missing_call_ids, expected_turn=observed_turn):
                            return
                        clear_result_broker(state)
                        _record_interrupted_turn(
                            state,
                            assistant_text=remote_tool_timeout_interruption_message(state),
                            reason=(
                                "remote_tool_preflight_failed"
                                if exc.classification == "preflight_failed"
                                else "remote_tool_results_deadline"
                            ),
                            detail=str(exc),
                        )
                        state["_error_logged_to_history"] = True
                        checkpoint = state.get("_session_checkpoint")
                        if callable(checkpoint):
                            checkpoint()
                    return
                except RemoteToolWaitCancelledError:
                    if not _same_turn_scope(state, turn_id, turn_token):
                        _log.info("_run_turn: cancelled remote tool wait for turn %r", turn_id)
                        return
                    raise
                except BaseException as exc:
                    with steering_lock(state):
                        if not _same_turn_scope(state, turn_id, turn_token):
                            _log.info(
                                "_run_turn: turn %r failed after being superseded; "
                                "suppressing stale error append",
                                turn_id,
                            )
                            return
                        if _is_transport_disconnect_exc(exc):
                            if retry_transport_once and not _turn_has_meaningful_progress(state):
                                retry_transport_once = False
                                _log.warning(
                                    "_run_turn: transport interrupted before meaningful "
                                    "progress; retrying once (%s)",
                                    type(exc).__name__,
                                )
                                _emit_progress_line(
                                    state,
                                    "Connection to the model/backend dropped; retrying turn once…",
                                )
                                continue
                            _log.warning(
                                "_run_turn: transport interrupted after progress; "
                                "preserving resumable state (%s)",
                                type(exc).__name__,
                            )
                            _handle_transport_interruption(state, exc)
                            raise
                        _log.exception("_run_turn: unhandled exception in run_turn")
                        if not state.get("assistant_text"):
                            state["assistant_text"] = (
                                f"ERROR: turn failed — {type(exc).__name__}: {exc}"
                            )
                        try:
                            state["_error_logged_to_history"] = True
                            _append_assistant(state)
                        except Exception:
                            _log.exception("_run_turn: could not save error message to history")
                    raise

            action = decision.action if decision else "agentic"
            with steering_lock(state):
                if not _same_turn_scope(state, turn_id, turn_token):
                    _log.info(
                        "_run_turn: turn %r was superseded before assistant append; "
                        "current turn is %r, skipping stale final response",
                        turn_id,
                        state.get("_current_turn_id"),
                    )
                    return
                if not str(state.get("assistant_text") or "").strip():
                    if not isinstance(turn_id, int) or not has_terminal_assistant_message(
                        state, turn_id
                    ):
                        _log.error("_run_turn: turn %r returned without a terminal response", turn_id)
                        state["assistant_text"] = (
                            "ERROR: turn stopped before producing a response. "
                            "Any saved tool results remain available, but no final answer was produced."
                        )
                state["last_agent"] = action
                state["last_engine"] = "agentic"

                try:
                    _append_assistant(state)
                except BaseException:
                    _log.exception("_run_turn: unhandled exception in _append_assistant")
                    raise
    finally:
        # Only the worker that still owns the active turn may clear these
        # shared markers. Detached/superseded workers can finish after a newer
        # user message has started another turn in the same session; clearing
        # blindly here makes the new turn look completed and lets stale finals
        # leak through reconnect/watch paths.
        with steering_lock(state):
            if not suspended and (state.get("_current_turn_uid"), state.get("_turn_token")) == observed_turn:
                state["_turn_in_flight"] = False
                state.pop("_pending_user_text", None)
            slots = state.get("_active_turn_slots")
            if isinstance(slots, list):
                try:
                    slots.remove(slot)
                except ValueError:
                    pass
        _active_agent_turn_end(slot)
