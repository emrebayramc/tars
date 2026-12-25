from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask

from tars.server.chat_state import _new_state, _now_utc
from tars.server.repository_context import apply_repository_context
from tars.server.request_workspace import validate_request_workspace
from tars.server.server_context import ServerContext, request_workspace_dir
from tars.server.session_exports import session_export_payload, session_prompt_export_payload, turn_export_payload
from tars.server.session_helpers import write_session_export_json_gzip
from tars.server.session_route_helpers import remove_export_file, resolve_user
from tars.server.session_store import (
    load_session as _load_session,
)
from tars.server.session_store import (
    save_session as _save_session,
)
from tars.server.session_store import session_matches_request
from tars.server.session_store import (
    session_path as _session_path,
)
from tars.server.stream_state import _live_stream_snapshot
from tars.transcripts import open_transcript_segments

# Server log lines name their session as `sid=<id>` or `sid="<id>"`.
_LOG_SID = re.compile(r'(?<![\w-])sid="?([^\s",\])]+)')
_log = logging.getLogger("tars.server")


def _tail_turns(request: Request) -> tuple[int | None, JSONResponse | None]:
    raw = request.query_params.get("tail_turns") or request.query_params.get("last_turns")
    if not raw:
        return None, None
    try:
        return max(1, min(int(raw), 50)), None
    except ValueError:
        return None, JSONResponse(
            {"error": "tail_turns must be an integer"}, status_code=400
        )


def _session_data(
    ctx: ServerContext, session_id: str
) -> tuple[dict | None, dict | None]:
    live_state = ctx.sessions.get(session_id)
    path = _session_path(working_dir=ctx.working_dir, session_id=session_id)
    if live_state is None and not path.exists():
        return None, None
    data = live_state or _load_session(working_dir=ctx.working_dir, session_id=session_id)
    return live_state, data


def _json_export_response(payload: dict, *, filename: str) -> Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _turn_log_events(session_id: str, turn_uid: str, turn_id: object) -> list[dict]:
    events: list[dict] = []
    with open_transcript_segments(session_id) as segments:
        for source in segments:
            for line in source:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if (event.get("turn_uid") == turn_uid
                        or event.get("steering_turn_uid") == turn_uid
                        or (not event.get("turn_uid") and event.get("turn_id") == turn_id)):
                    events.append(event)
    return events


def register_session_portability_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/sessions/export/{session_id}")
    def api_sessions_export(session_id: str, request: Request):
        tail_turns, error = _tail_turns(request)
        if error:
            return error
        workspace_dir = request_workspace_dir(request)
        live_state, data = _session_data(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        matches_request = session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir
        )
        if not matches_request:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        include_prompts = (request.query_params.get("include_prompts") or "").lower() in {
            "1",
            "true",
            "yes",
        }
        export_format = (request.query_params.get("format") or "json").lower()
        if export_format not in {"json", "gzip", "gz"}:
            return JSONResponse({"error": "format must be json or gzip"}, status_code=400)
        export = session_export_payload(
            session_id=session_id,
            state=data,
            tail_turns=tail_turns,
            include_prompts=include_prompts,
        )
        if live_state is not None:
            export["live_stream"] = _live_stream_snapshot(live_state)
        safe_sid = "".join(ch for ch in session_id if ch.isalnum() or ch in {"-", "_"})[:12] or "session"
        if export_format in {"gzip", "gz"}:
            with NamedTemporaryFile(
                prefix="tars-session-",
                suffix=".json.gz",
                delete=False,
            ) as temp:
                export_path = Path(temp.name)
            try:
                write_session_export_json_gzip(export, export_path)
            except Exception:
                export_path.unlink(missing_ok=True)
                raise
            return FileResponse(
                export_path,
                media_type="application/gzip",
                filename=f"tars-session-{safe_sid}.json.gz",
                background=BackgroundTask(remove_export_file, export_path),
            )
        return _json_export_response(
            export,
            filename=f"tars-session-{safe_sid}.json",
        )


    @app.get("/api/sessions/{session_id}/turns/{turn_uid}/export")
    def api_turn_export(session_id: str, turn_uid: str, request: Request):
        workspace_dir = request_workspace_dir(request)
        _, data = _session_data(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        if not session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir
        ):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        include_prompts = (
            request.query_params.get("include_prompts") or ""
        ).lower() in {"1", "true", "yes"}
        export = turn_export_payload(
            session_id=session_id, state=data, turn_uid=turn_uid, include_prompts=include_prompts
        )
        if export is None:
            return JSONResponse({"error": "Unknown turn uid"}, status_code=404)
        return _json_export_response(
            export,
            filename=f"tars-turn-{turn_uid}.json",
        )

    @app.get("/api/sessions/{session_id}/turns/{turn_uid}/logs")
    def api_turn_logs(session_id: str, turn_uid: str, request: Request):
        workspace_dir = request_workspace_dir(request)
        _, data = _session_data(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        if not session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir
        ):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        export = turn_export_payload(session_id=session_id, state=data, turn_uid=turn_uid)
        if export is None:
            return JSONResponse({"error": "Unknown turn uid"}, status_code=404)
        turn = export["turn"]
        events = _turn_log_events(session_id, turn_uid, turn.get("turn_id"))
        turn_key = str(turn.get("turn_id"))
        return JSONResponse(
            {"ok": True, "session_id": session_id, "turn_uid": turn_uid, "events": events,
             "execution_events": (turn.get("extras") or {}).get("execution_events", []),
             "outcome": (turn.get("extras") or {}).get("outcome"),
             "remote_tool_execution": export["remote_tool_execution_by_turn"].get(turn_key, {}),
             "chain_telemetry": export["turn_chain_telemetry_by_turn"].get(turn_key, [])}
        )

    @app.get("/api/sessions/prompts/{session_id}")
    def api_sessions_prompts(session_id: str, request: Request):
        tail_turns, error = _tail_turns(request)
        if error:
            return error
        workspace_dir = request_workspace_dir(request)
        live_state, data = _session_data(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        matches_request = session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir
        )
        if not matches_request:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        export = session_prompt_export_payload(
            session_id=session_id,
            state=data,
            tail_turns=tail_turns,
        )
        if live_state is not None:
            export["live_stream"] = _live_stream_snapshot(live_state)
        return _json_export_response(
            export,
            filename=f"tars-session-prompts-{session_id[:12]}.json",
        )

    @app.get("/api/sessions/logs/{session_id}")
    def api_sessions_logs(session_id: str, request: Request):
        raw = request.query_params.get("tail_lines") or request.query_params.get("lines")
        try:
            tail_lines = max(10, min(int(raw), 5000)) if raw else 800
        except ValueError:
            return JSONResponse({"error": "tail_lines must be an integer"}, status_code=400)
        workspace_dir = request_workspace_dir(request)
        _, data = _session_data(ctx, session_id)
        if data is None:
            return JSONResponse({"error": "Unknown session id"}, status_code=404)
        matches_request = session_matches_request(
            data, user_id=resolve_user(ctx, request), workspace_dir=workspace_dir
        )
        if not matches_request:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        raw_log = os.environ.get("TARS_LOG_FILE")
        log_path = (
            Path(raw_log).resolve()
            if raw_log
            else (Path(ctx.working_dir) / ".tars" / "server.log").resolve()
        )
        if not log_path.exists():
            return JSONResponse({"error": "server log not found"}, status_code=404)
        try:
            with log_path.open("rb") as file:
                file.seek(0, os.SEEK_END)
                file.seek(max(0, file.tell() - 5 * 1024 * 1024))
                lines = file.read().decode("utf-8", errors="replace").splitlines()
            matching = [line for line in lines if session_id in _LOG_SID.findall(line)]
            return JSONResponse(
                {
                    "ok": True,
                    "session_id": session_id,
                    "session_title": data.get("title") or "",
                    "log_path": str(log_path),
                    "lines": matching[-tail_lines:],
                }
            )
        except Exception as exc:
            _log.warning("failed to read server log for sid=%s: %s", session_id, exc)
            return JSONResponse(
                {"error": "failed to read server log"},
                status_code=500,
            )

    @app.post("/api/sessions/import")
    async def api_sessions_import(request: Request) -> JSONResponse:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("history"), list):
            return JSONResponse({"error": "This file is not an exported TARS session."}, status_code=400)
        workspace_dir = validate_request_workspace(body.get("working_dir"))
        user_id = resolve_user(ctx, request)
        new_id = secrets.token_urlsafe(18)
        state = _new_state(
            working_dir=workspace_dir or ctx.working_dir,
            user_id=user_id,
        )
        state.update(
            {
                "session_id": new_id,
                "title": body.get("title", "Imported Session"),
                "title_generated": bool(body.get("title")),
                "created_at": body.get("created_at") or _now_utc(),
                "updated_at": _now_utc(),
                "history": body["history"],
            }
        )
        if workspace_dir is not None:
            apply_repository_context(state, workspace_dir)
        ctx.sessions[new_id] = state
        ctx.locks[new_id] = asyncio.Lock()
        await asyncio.to_thread(
            _save_session, working_dir=ctx.working_dir, session_id=new_id, state=state,
        )
        response = JSONResponse({"ok": True, "session_id": new_id})
        response.set_cookie("tars_session", new_id, httponly=True, samesite="lax")
        return response
