from __future__ import annotations

import asyncio
import base64
import logging
from json import JSONDecodeError
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.attachments import is_image_mime
from tars.server.auth import LOCAL_USER_ID
from tars.server.server_context import ServerContext, request_user_id, signal_session_update
from tars.server.session_store import session_matches_request

_log = logging.getLogger("tars.server")


def _injected_image_attachments(payload: dict[str, Any]) -> list[dict[str, str]]:
    files = payload.get("files")
    if not isinstance(files, list):
        return []
    attachments: list[dict[str, str]] = []
    for file in files:
        if not isinstance(file, dict):
            continue
        mime = str(file.get("mime") or "").strip().lower()
        data = str(file.get("data") or "").strip()
        if not is_image_mime(mime) or not data:
            continue
        try:
            base64.b64decode(data, validate=True)
        except (ValueError, TypeError):
            continue
        name = str(file.get("name") or "image").strip() or "image"
        attachments.append({"name": name, "mime": mime, "data_url": f"data:{mime};base64,{data}"})
    return attachments


def register_turn_injection_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.post("/api/sessions/{session_id}/turn-injections")
    async def inject_into_turn(session_id: str, request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except (JSONDecodeError, UnicodeDecodeError):
            return JSONResponse({"error": "invalid JSON body"}, status_code=400)
        payload = payload if isinstance(payload, dict) else {}
        message = str(payload.get("message") or "").strip()
        attachments = _injected_image_attachments(payload)
        if not message and not attachments:
            return JSONResponse({"error": "message or image is required"}, status_code=400)

        state = ctx.sessions.get(session_id)
        user_id = request_user_id(
            request, default=ctx.auth.default_user_id if ctx.auth else LOCAL_USER_ID
        )
        if not state or not session_matches_request(state, user_id=user_id):
            return JSONResponse({"error": "session not found"}, status_code=404)
        from tars.turn_steering import accept_steering

        try:
            receipt = await asyncio.to_thread(
                accept_steering, state, str(payload.get("message_id") or uuid4()),
                message, attachments,
            )
        except ValueError as error:
            _log.warning("turn injection rejected sid=%s: %s", session_id, error)
            return JSONResponse({"error": "Turn injection rejected"}, status_code=409)
        signal_session_update(ctx, session_id)
        return JSONResponse({"ok": True, **receipt})
