from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars.server.server_context import ServerContext
from tars.server.session_route_helpers import admin_forbidden

_SETTINGS_KEYS: list[str] = [
    "AZURE_OPENAI_ENDPOINT",
    "AZURE_OPENAI_API_KEY",
    "AZURE_OPENAI_API_VERSION",
    "TARS_AGENTIC_MODEL",
    "TARS_ORCHESTRATOR_MODEL",
    "TARS_CODING_MODEL",
    "TARS_MEMORY_MODEL",
    "TARS_TURN_TIMEOUT",
]
_SECRET_KEYS = {"AZURE_OPENAI_API_KEY"}
_URL_KEYS = {"AZURE_OPENAI_ENDPOINT"}
_INT_KEYS = {"TARS_TURN_TIMEOUT"}
_settings_save_lock = threading.Lock()
_log = logging.getLogger("tars.server")


def _mask(key: str, value: str) -> str:
    if key in _SECRET_KEYS and len(value) > 4:
        return "*" * (len(value) - 4) + value[-4:]
    return value


def _env_file_path(working_dir: str) -> Path:
    return Path(working_dir) / ".env"


def _read_env_file(working_dir: str) -> dict[str, str]:
    path = _env_file_path(working_dir)
    if not path.exists():
        return {}
    result: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key.strip()] = value.strip().strip('"').strip("'")
    return result


def _write_env_file(working_dir: str, updates: dict[str, str]) -> None:
    path = _env_file_path(working_dir)
    lines: list[str] = []
    if path.exists():
        lines = path.read_text().splitlines()

    updated_keys: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}")
                updated_keys.add(key)
                continue
        new_lines.append(line)

    for key, value in updates.items():
        if key not in updated_keys:
            new_lines.append(f"{key}={value}")

    path.write_text("\n".join(new_lines) + "\n")


def _setting_value(key: str, raw: object) -> str:
    """One `.env` line value: a single line of text, typed per key."""
    if key in _INT_KEYS and isinstance(raw, int) and not isinstance(raw, bool):
        raw = str(raw)
    if not isinstance(raw, str):
        raise ValueError(f"{key} must be a string")
    value = raw.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{key} must not contain control characters")
    if not value:
        return value
    if key in _INT_KEYS and not (value.isascii() and value.isdigit()):
        raise ValueError(f"{key} must be a whole number of seconds")
    if key in _URL_KEYS:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"{key} must be an http(s) URL")
    return value


def _save_settings(working_dir: str, body: dict[str, object]) -> list[str]:
    values = {key: _setting_value(key, body[key]) for key in _SETTINGS_KEYS if key in body}
    with _settings_save_lock:
        updates: dict[str, str] = {}
        env_values = _read_env_file(working_dir)
        for key, value in values.items():
            current = env_values.get(key) or os.environ.get(key, "")
            if not value:
                continue
            if key in _SECRET_KEYS and value == _mask(key, current):
                continue
            if value == current:
                continue
            updates[key] = value

        if updates:
            _write_env_file(working_dir, updates)
            os.environ.update(updates)
        return list(updates)


def register_settings_routes(app: FastAPI, ctx: ServerContext) -> None:
    @app.get("/api/settings")
    def api_settings() -> JSONResponse:
        env_values = _read_env_file(ctx.working_dir)
        settings: dict[str, str] = {}
        for key in _SETTINGS_KEYS:
            raw = env_values.get(key, os.environ.get(key, ""))
            settings[key] = _mask(key, raw)
        return JSONResponse(settings)

    @app.post("/api/settings")
    async def api_settings_save(request: Request) -> JSONResponse:
        forbidden = admin_forbidden(ctx, request)
        if forbidden is not None:
            return forbidden
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "body must be an object"}, status_code=400)
        try:
            updated = await asyncio.to_thread(_save_settings, ctx.working_dir, body)
        except ValueError as exc:
            _log.warning("invalid settings update: %s", exc)
            return JSONResponse({"ok": False, "error": "Invalid settings value"}, status_code=400)
        return JSONResponse({"ok": True, "updated": updated})
