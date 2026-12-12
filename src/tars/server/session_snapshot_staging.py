"""Prepare large session snapshots without holding the recovery journal lock."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

_log = logging.getLogger("tars.server")


def stage_session_snapshot(
    path: Path,
    state: dict[str, Any],
    generation: int,
    snapshot: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[Path, dict[str, Any]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    persisted_state = snapshot(state)
    persisted_state["_checkpoint_generation"] = generation
    started = time.monotonic()
    encoded_at = started
    phase = "encode"
    try:
        payload = json.dumps(persisted_state, ensure_ascii=False, indent=2)
        encoded_at = time.monotonic()
        phase = "write"
        temporary.write_text(payload, encoding="utf-8")
    except BaseException:
        _log.exception(
            "session snapshot failed sid=%s phase=%s elapsed_ms=%.1f",
            path.stem, phase, (time.monotonic() - started) * 1000,
        )
        temporary.unlink(missing_ok=True)
        raise
    finished = time.monotonic()
    if finished - started >= 1:
        _log.warning(
            "session snapshot slow sid=%s encode_ms=%.1f write_ms=%.1f chars=%d",
            path.stem, (encoded_at - started) * 1000, (finished - encoded_at) * 1000,
            len(payload),
        )
    return temporary, persisted_state
