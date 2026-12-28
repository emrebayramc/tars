from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Both names are in use for the list of servers.
_SERVER_KEYS = ("mcpServers", "servers")
_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def _config_path(cwd: str) -> Path:
    return Path(cwd).resolve() / ".tars" / "mcp.json"


def _empty_config() -> dict[str, Any]:
    return {"version": 1, "mcpServers": {}}


def _load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_config()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("MCP config must be a JSON object")
    data.setdefault("mcpServers", {})
    for key in _SERVER_KEYS:
        if not isinstance(data.get(key, {}), dict):
            raise ValueError(f"MCP config {key} must be an object")
    data.setdefault("version", 1)
    return data


def _write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): "<redacted>" for k in sorted(value)}
    return value


def _redacted_config(data: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(data))
    for server in (server for key in _SERVER_KEYS for server in out.get(key, {}).values()):
        if isinstance(server, dict):
            if "env" in server:
                server["env"] = _redact(server["env"])
            if "headers" in server:
                server["headers"] = _redact(server["headers"])
    return out


def _require_name(name: str | None) -> str:
    value = (name or "").strip()
    if not _SERVER_NAME_RE.fullmatch(value):
        raise ValueError(
            "MCP server name must be 1-80 chars: letters, numbers, dot, dash, underscore"
        )
    return value


def _string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be an array of strings")
    return value


def _string_map(value: Any, field: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ValueError(f"{field} must be an object of string keys and string values")
    return dict(value)


def _normalize_transport(value: str | None) -> str:
    mode = (value or "stdio").strip().lower()
    if mode in {"streamable-http", "streamable_http"}:
        return "http"
    return mode


def _server_definition(
    *,
    transport: str,
    command: str | None,
    args: Any,
    env: Any,
    cwd: str | None,
    url: str | None,
    headers: Any,
) -> dict[str, Any]:
    mode = _normalize_transport(transport)
    if mode not in {"stdio", "http", "sse"}:
        raise ValueError("transport must be one of: stdio, http, sse, streamable-http")

    server: dict[str, Any] = {"transport": mode}
    if mode == "stdio":
        cmd = (command or "").strip()
        if not cmd:
            raise ValueError("stdio MCP servers require command")
        server["command"] = cmd
        server["args"] = _string_list(args, "args")
        server["env"] = _string_map(env, "env")
        if cwd and cwd.strip():
            server["cwd"] = cwd.strip()
    else:
        endpoint = (url or "").strip()
        if not endpoint:
            raise ValueError("http/sse MCP servers require url")
        if not (endpoint.startswith("http://") or endpoint.startswith("https://")):
            raise ValueError("url must start with http:// or https://")
        server["url"] = endpoint
        server["headers"] = _string_map(headers, "headers")
    return server


def manage_mcp_servers(
    *,
    cwd: str,
    operation: str,
    name: str | None = None,
    transport: str = "stdio",
    command: str | None = None,
    args: Any = None,
    env: Any = None,
    server_cwd: str | None = None,
    url: str | None = None,
    headers: Any = None,
) -> str:
    """List/add/remove MCP server definitions in `<workspace>/.tars/mcp.json`."""
    path = _config_path(cwd)
    data = _load_config(path)
    op = (operation or "").strip().lower()

    if op == "list":
        return json.dumps(
            {
                "path": str(path),
                "config": _redacted_config(data),
            },
            indent=2,
            sort_keys=True,
        )

    server_name = _require_name(name)
    if op == "remove":
        holders = [data[key] for key in _SERVER_KEYS if server_name in data.get(key, {})]
        existed = bool(holders)
        for servers in holders:
            del servers[server_name]
        data["updatedAt"] = datetime.now(UTC).isoformat()
        _write_config(path, data)
        return json.dumps(
            {
                "ok": True,
                "operation": "remove",
                "removed": existed,
                "name": server_name,
                "path": str(path),
                "config": _redacted_config(data),
            },
            indent=2,
            sort_keys=True,
        )

    if op == "add":
        server = _server_definition(
            transport=transport,
            command=command,
            args=args,
            env=env,
            cwd=server_cwd,
            url=url,
            headers=headers,
        )
        key = "servers" if server_name in data.get("servers", {}) else "mcpServers"
        data[key][server_name] = server
        data["updatedAt"] = datetime.now(UTC).isoformat()
        _write_config(path, data)
        return json.dumps(
            {
                "ok": True,
                "operation": "add",
                "name": server_name,
                "path": str(path),
                "config": _redacted_config(data),
            },
            indent=2,
            sort_keys=True,
        )

    raise ValueError("operation must be one of: list, add, remove")
