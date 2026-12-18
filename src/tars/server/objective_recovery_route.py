"""Admission and settlement of a recovered objective during a chat request."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from functools import partial

from fastapi.responses import JSONResponse

from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.server.async_session_io import persist_session
from tars.server.chat_state import _now_utc
from tars.server.objective_recovery import (
    objective_recovery_storage,
    recover_objective_before_new_turn,
)
from tars.server.queued_turn_receipts import remember_queued_request, save_chat_turn
from tars.server.session_store import save_session, session_path
from tars.server.staged_approval_turn import StagedApprovalTurn
from tars.server.stream_state import _record_interrupted_turn
from tars.server.turn_journal import interrupt_open_turns
from tars.turn_steering import steering_lock

_ADMISSION_KEY = "objective_recovery_admission"
_log = logging.getLogger("tars.server")


def pending_recovery_admission(state):
    return next(
        (turn for turn in reversed(state.get("turns") or [])
         if isinstance(turn, dict) and turn.get(_ADMISSION_KEY)),
        None,
    )


def interrupt_recovery_admission(state, *, reason: str) -> None:
    interrupt_open_turns(
        state, updated_at=_now_utc(), reason=reason,
        assistant_text=f"{reason} Resend the message to retry.",
    )
    state["_turn_in_flight"] = False
    state.pop("_pending_user_text", None)
    state.pop("_running_turn_id", None)


def _require_saved_turn(state, *, working_dir: str, session_id: str, admitted: bool) -> None:
    try:
        snapshot = json.loads(session_path(
            working_dir=working_dir, session_id=session_id,
        ).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "accepted turn could not be verified on disk",
        ) from exc
    if not isinstance(snapshot, dict):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "accepted turn snapshot is invalid",
        )
    turn_uid = state.get("_current_turn_uid")
    turns = snapshot.get("turns") or []
    users = [entry for entry in snapshot.get("history") or []
             if isinstance(entry, dict) and entry.get("role") == "user"]
    if (snapshot.get("_current_turn_uid") != turn_uid or not users
            or users[-1].get("turn_uid") != turn_uid or not turns
            or turns[-1].get("turn_uid") != turn_uid
            or bool(turns[-1].get(_ADMISSION_KEY)) != admitted):
        raise ObjectiveRuntimeError(
            "pending_checkpoint", "accepted turn was not saved before objective recovery",
        )


def recovery_preflight_error(state) -> JSONResponse | None:
    if pending_recovery_admission(state) is not None:
        state["_objective_recovery_pending"] = True
    if not state.get("_objective_recovery_pending"):
        return None
    try:
        objective_recovery_storage(state)
    except ObjectiveRuntimeError as exc:
        _log.warning("objective recovery preflight blocked: %s", exc)
        return JSONResponse(
            {"error": "objective_recovery_blocked", "detail": "Objective recovery is currently unavailable."},
            status_code=409,
        )
    return None


async def persist_chat_admission(
    state, *, working_dir: str, session_id: str, expected_turn: tuple[str, str],
    staged: StagedApprovalTurn | None = None, message_id: str = "", origin_id: str = "",
) -> JSONResponse | None:
    turn = state["turns"][-1] if state.get("_objective_recovery_pending") else None
    if turn is not None:
        turn[_ADMISSION_KEY] = True
    live = staged.live if staged is not None else state
    published = staged is None
    if staged is not None:
        remember_queued_request(state, message_id, origin_id)
    save = staged.save if staged is not None else partial(
        save_chat_turn, expected_turn=expected_turn, message_id=message_id, origin_id=origin_id,
    )
    started = time.monotonic()
    phase = "save"
    try:
        if not await persist_session(save, working_dir, session_id, live):
            if staged is None:
                def reject_uncommitted_turn() -> None:
                    with steering_lock(state):
                        if (state.get("_current_turn_uid"), state.get("_turn_token")) != expected_turn:
                            return
                        _record_interrupted_turn(
                            state, assistant_text="The message could not be saved. No tools ran.",
                            reason="admission_persistence_failed",
                        )
                        if turn is not None:
                            turn.pop(_ADMISSION_KEY, None)

                await asyncio.to_thread(reject_uncommitted_turn)
            return JSONResponse({
                "error": "admission_persistence_failed",
                "message": "The message could not be saved. No tools ran.",
            }, status_code=503)
        published = True
        if staged is not None:
            staged.record_user(session_id)
        if turn is None:
            return None
        phase = "verify_saved_turn"
        await asyncio.to_thread(
            _require_saved_turn, live, working_dir=working_dir,
            session_id=session_id, admitted=True,
        )
        phase = "objective_recovery"
        await asyncio.to_thread(recover_objective_before_new_turn, live)
        for entry in live["turns"]:
            entry.pop(_ADMISSION_KEY, None)
        phase = "save_recovery"
        await persist_session(save_session, working_dir, session_id, live)
        await asyncio.to_thread(
            _require_saved_turn, live, working_dir=working_dir,
            session_id=session_id, admitted=False,
        )
    except Exception as exc:
        if not published or turn is None:
            raise
        turn[_ADMISSION_KEY] = True
        interrupt_recovery_admission(live, reason=f"Objective recovery blocked: {exc}.")
        await persist_session(save_session, working_dir, session_id, live)
        if not isinstance(exc, ObjectiveRuntimeError):
            raise
        _log.warning("objective recovery admission blocked sid=%s: %s", session_id, exc)
        return JSONResponse(
            {"error": "objective_recovery_blocked", "detail": "Objective recovery is currently unavailable."},
            status_code=409,
        )
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= 1:
            _log.warning(
                "chat admission persistence slow sid=%s last_phase=%s elapsed_ms=%.1f",
                session_id, phase, elapsed * 1000,
            )
    return None
