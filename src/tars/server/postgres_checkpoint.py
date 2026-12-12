"""Opt-in transactional checkpoint journal on a dedicated PostgreSQL database."""

from __future__ import annotations

import base64
import json
import os
import threading
from typing import Any

_pool_lock = threading.Lock()
_pool: Any = None
_pool_url: str | None = None
_NUL_ENVELOPE = "_tars_nul_json_v1"


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(key) or _contains_nul(item)
                   for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_nul(item) for item in value)
    return False


def _jsonb_payload(value: dict[str, Any], *, journal_sequence: int | None = None) -> dict[str, Any]:
    if not _contains_nul(value):
        return value
    encoded = base64.b64encode(
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    envelope = {_NUL_ENVELOPE: encoded}
    if journal_sequence is not None:
        envelope["journal_sequence"] = journal_sequence
    return envelope


def _decoded_payload(value: dict[str, Any]) -> dict[str, Any]:
    if _NUL_ENVELOPE not in value:
        return value
    return json.loads(base64.b64decode(value[_NUL_ENVELOPE], validate=True))


def enabled() -> bool:
    return bool(os.environ.get("TARS_CHECKPOINT_DATABASE_URL"))


def _connection_pool() -> Any:
    global _pool, _pool_url
    url = os.environ.get("TARS_CHECKPOINT_DATABASE_URL")
    if not url:
        raise RuntimeError("TARS_CHECKPOINT_DATABASE_URL is required for PostgreSQL journaling")
    with _pool_lock:
        if _pool is None or _pool_url != url:
            from psycopg_pool import ConnectionPool

            previous = _pool
            _pool = ConnectionPool(
                conninfo=url,
                min_size=0,
                max_size=8,
                timeout=5,
                kwargs={"connect_timeout": 5},
            )
            _pool_url = url
            if previous is not None:
                previous.close()
        return _pool


def check_ready() -> None:
    with _connection_pool().connection() as connection:
        connection.execute("SELECT 1 FROM tars_checkpoint_journal LIMIT 0")
        connection.execute("SELECT 1 FROM tars_remote_tool_calls LIMIT 0")


def _prune_old_calls(
    executor: Any, session_id: str, generation: int, state: dict[str, Any]
) -> None:
    pending = state.get("_tool_calls_pending")
    pending_ids = list({
        call["call_id"]
        for batch in pending if isinstance(batch, list)
        for call in batch if isinstance(call, dict) and isinstance(call.get("call_id"), str)
    }) if isinstance(pending, list) else []
    executor.execute(
        "DELETE FROM tars_remote_tool_calls "
        "WHERE session_id = %s AND generation < %s "
        "AND (result IS NOT NULL OR NOT (call_id = ANY(%s)))",
        (session_id, generation, pending_ids),
    )


def append(session_id: str, generation: int, record: dict[str, Any]) -> None:
    from psycopg.types.json import Jsonb

    event = record.get("event") or {}
    turn_id = event.get("turn_id")
    if not isinstance(turn_id, int):
        turn_id = record.get("state", {}).get("_current_turn_id")
    if not isinstance(turn_id, int):
        turn_id = -1
    with _connection_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO tars_checkpoint_journal (session_id, generation, payload) "
                "VALUES (%s, %s, %s)",
                (session_id, generation, Jsonb(_jsonb_payload(
                    record, journal_sequence=record["journal_sequence"],
                ))),
            )
            if event.get("kind") == "remote_dispatch":
                for call in event.get("batch", []):
                    call_id = call.get("call_id") if isinstance(call, dict) else None
                    if not isinstance(call_id, str) or not call_id:
                        continue
                    cursor.execute(
                        "INSERT INTO tars_remote_tool_calls "
                        "(session_id, turn_id, call_id, generation, dispatch) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT (session_id, turn_id, call_id) DO UPDATE "
                        "SET dispatch = COALESCE("
                        "tars_remote_tool_calls.dispatch, EXCLUDED.dispatch)",
                        (session_id, turn_id, call_id, generation, Jsonb(_jsonb_payload(call))),
                    )
            elif event.get("kind") == "remote_results":
                for result in event.get("results", []):
                    call_id = result.get("tool_call_id") if isinstance(result, dict) else None
                    if not isinstance(call_id, str) or not call_id:
                        continue
                    cursor.execute(
                        "INSERT INTO tars_remote_tool_calls "
                        "(session_id, turn_id, call_id, generation, result) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT (session_id, turn_id, call_id) DO UPDATE "
                        "SET result = COALESCE(tars_remote_tool_calls.result, EXCLUDED.result), "
                        "generation = GREATEST(tars_remote_tool_calls.generation, "
                        "EXCLUDED.generation)",
                        (session_id, turn_id, call_id, generation, Jsonb(_jsonb_payload(result))),
                    )
            _prune_old_calls(
                cursor, session_id, max(0, generation - 1), record.get("state") or {},
            )


def records(
    session_id: str, generation: int, *, include_previous: bool = False,
) -> list[dict[str, Any]]:
    with _connection_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM tars_checkpoint_journal "
                "WHERE session_id = %s AND generation IN (%s, %s) ORDER BY sequence",
                (session_id, generation, generation - 1 if include_previous else generation),
            )
            return [_decoded_payload(row[0]) for row in cursor.fetchall()]


def compact(
    session_id: str, generation: int, state: dict[str, Any],
    snapshot_sequence: int,
) -> None:
    with _connection_pool().connection() as connection:
        connection.execute(
            "DELETE FROM tars_checkpoint_journal "
            "WHERE session_id = %s AND (generation < %s OR "
            "(generation = %s AND COALESCE((payload->>'journal_sequence')::bigint, 0) <= %s))",
            (session_id, generation - 1, generation - 1, snapshot_sequence),
        )
        _prune_old_calls(connection, session_id, max(0, generation - 1), state)


def delete(session_id: str) -> None:
    with _connection_pool().connection() as connection:
        connection.execute(
            "DELETE FROM tars_checkpoint_journal WHERE session_id = %s", (session_id,)
        )
        connection.execute(
            "DELETE FROM tars_remote_tool_calls WHERE session_id = %s", (session_id,)
        )
