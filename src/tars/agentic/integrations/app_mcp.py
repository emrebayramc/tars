"""The desktop app's MCP servers, for the server that the app starts itself."""
from __future__ import annotations

import os
import threading
from concurrent.futures import Future
from typing import Any

import httpx

from tars.agentic.tools.tool_timeout import timeout_seconds_for_args

# The first use waits for the user to allow the servers. Stop ends the wait.
_LIST_TIMEOUT_S = 600.0

_connection: tuple[str, str] | None = None


def adopt_app_connection() -> None:
    """Take the app's address and token out of the environment, which commands inherit."""
    global _connection
    url = os.environ.pop("TARS_APP_MCP_URL", "")
    token = os.environ.pop("TARS_APP_MCP_TOKEN", "")
    _connection = (url, token) if url and token else None


def call_app_mcp(name: str, args: dict[str, Any], cwd: str, state: dict[str, Any] | None, turn_ref: object) -> str:
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated

    if _connection is None:
        return (
            f"ERROR: {name} works only in the TARS app, with the server that the app starts or with an access key. "
            "Tell the user; do not start the servers another way."
        )
    url, token = _connection
    timeout = _LIST_TIMEOUT_S if name == "MCPListTools" else timeout_seconds_for_args(name, args)
    reply: Future[httpx.Response] = Future()

    def request() -> None:
        try:
            reply.set_result(httpx.post(
                url, json={"tool": name, "args": args, "cwd": cwd}, headers={"Authorization": f"Bearer {token}"},
                timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False,
            ))
        except BaseException as exc:
            reply.set_exception(exc)

    threading.Thread(target=request, name="app-mcp", daemon=True).start()
    while True:
        try:
            response = reply.result(timeout=0.2)
            break
        except TimeoutError:
            if state is not None and _turn_was_invalidated(state, turn_ref):
                return "ERROR: The user stopped this turn while the MCP call was running. Its outcome is unknown."
    if response.is_success:
        return response.text
    return f"ERROR: {response.text or response.status_code}"
