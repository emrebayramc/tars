"""Own admission resources until a background turn accepts their ownership."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi.responses import JSONResponse

from tars.logging_context import bind_logging_context
from tars.server import agent_turns
from tars.server.turn_cancellation import (
    mark_cancellation_drained,
    session_is_draining,
    wait_for_cancellation_commit,
)

_Result = TypeVar("_Result")
_background_completions: set[asyncio.Task[Any]] = set()


@dataclass(eq=False)
class PendingChatAdmission:
    identity: tuple[str, str]
    cancelled: bool = False

    @property
    def turn_uid(self) -> str:
        return self.identity[0]

    def progress_text(self) -> str:
        return (
            "Cancelling message startup..." if self.cancelled
            else "Saving and preparing your message. No tools have started."
        )


def pending_chat_admission(state: dict) -> PendingChatAdmission | None:
    pending = state.get("_chat_admission_pending")
    return pending if isinstance(pending, PendingChatAdmission) else None


def draining_turn_response(state: dict, lock: asyncio.Lock) -> JSONResponse | None:
    if not session_is_draining(state, lock):
        return None
    return JSONResponse({
        "ok": False, "error": "session_draining",
        "detail": "The cancelled turn is still settling; this message was not started.",
    }, status_code=409)


def release_turn_lock(lock: asyncio.Lock, state: dict) -> None:
    mark_cancellation_drained(state)
    lock.release()


@dataclass
class TurnAdmission:
    lock: asyncio.Lock
    state: dict
    slot: str | None = None
    executor: ThreadPoolExecutor | None = None
    future: Future[Any] | None = None
    transferred: bool = False

    def reserve(self) -> bool:
        if self.slot is None:
            self.slot = agent_turns.try_active_agent_turn_begin()
        return self.slot is not None

    def transfer(self) -> TurnAdmission:
        """Move startup ownership out of the request's lifetime exactly once."""
        if self.slot is None or self.transferred or self.future is not None:
            raise RuntimeError("turn admission is not ready for startup handoff")
        owner = TurnAdmission(self.lock, self.state, slot=self.slot)
        self.slot = None
        self.transferred = True
        return owner

    def launch(
        self, *, ctx: Any, session_id: str, state: dict[str, Any],
        working_dir: str, on_update: Any, expected_turn: tuple[str, str],
    ) -> tuple[Future, asyncio.Task]:
        from tars.server.turn_jobs import run_turn_completion, submit_turn_job

        if self.slot is None or self.transferred or self.future is not None:
            raise RuntimeError("turn admission is not ready for worker handoff")
        turn_id = state.get("_current_turn_id")
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = submit_turn_job(
            self.executor, state=state, user_text=state["user_text"], slot=self.slot,
            expected_turn=expected_turn,
        )
        # The worker now owns its concurrency slot; the completion owns the lock.
        self.slot = None
        completion = asyncio.create_task(run_turn_completion(
            self.future, ctx=ctx, session_id=session_id, state=state, lock=self.lock,
            working_dir=working_dir,
            turn_id=turn_id if isinstance(turn_id, int) else None,
            turn_token=expected_turn[1], on_update=on_update, executor=self.executor,
        ))
        _background_completions.add(completion)
        completion.add_done_callback(_background_completions.discard)
        self.transferred = True
        return self.future, completion

    def complete_in_background(self, complete: Callable[[], Awaitable[_Result]]) -> asyncio.Task[_Result]:
        """Return the terminal result while retaining the lock for a running worker."""
        if self.slot is None or self.transferred or self.future is not None:
            raise RuntimeError("turn admission is not ready for completion handoff")

        async def finish() -> _Result:
            try:
                return await complete()
            finally:
                if self.future is not None and not self.future.done():
                    draining = asyncio.create_task(self._release())
                    _background_completions.add(draining)
                    draining.add_done_callback(_background_completions.discard)
                else:
                    await self._release()

        task = asyncio.create_task(finish())
        _background_completions.add(task)
        task.add_done_callback(_background_completions.discard)
        self.transferred = True
        return task

    async def release(self) -> None:
        if not self.transferred:
            await self._release()

    async def _release(self) -> None:
        try:
            if self.future is not None:
                # Draining waits on worker exit, not its outcome.
                await asyncio.wait((asyncio.wrap_future(self.future),))
            await wait_for_cancellation_commit(self.state, None)
        finally:
            agent_turns.active_agent_turn_end(self.slot)
            if self.executor is not None:
                self.executor.shutdown(wait=False)
            release_turn_lock(self.lock, self.state)


@asynccontextmanager
async def admit_turn(lock: asyncio.Lock, *, state: dict, session_id: str, turn_id: object = None):
    with bind_logging_context(session_id=session_id, turn_id=turn_id):
        await lock.acquire()
        admission = TurnAdmission(lock, state)
        try:
            await wait_for_cancellation_commit(state, None)
            # A prior recovery worker may have released the lock without an admission.
            mark_cancellation_drained(state)
            yield admission
        finally:
            await admission.release()
