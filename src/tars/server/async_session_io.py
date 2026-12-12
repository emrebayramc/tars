"""Run synchronous session persistence without blocking the API event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar

_Result = TypeVar("_Result")


async def persist_session(
    save: Callable[..., _Result], working_dir: str, session_id: str, state: dict[str, Any]
) -> _Result:
    save_task = asyncio.create_task(
        asyncio.to_thread(
            partial(save, working_dir=working_dir, session_id=session_id, state=state)
        )
    )
    try:
        return await asyncio.shield(save_task)
    except asyncio.CancelledError:
        while not save_task.done():
            try:
                await asyncio.shield(save_task)
            except asyncio.CancelledError:
                continue
        save_task.result()
        raise
