"""HTTP/SSE transport helpers for the TARS terminal client."""
from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.parse
import urllib.request
from typing import Any

import httpx
from rich.console import Console

_DEFAULT_SERVER = "http://127.0.0.1:8787"


def server_url() -> str:
    return (os.environ.get("TARS_SERVER_URL") or _DEFAULT_SERVER).rstrip("/")


def http_turn_timeout_seconds() -> float:
    """Must exceed server _turn_timeout_seconds (default 1800) so the client does not abort first."""
    raw = (os.environ.get("TARS_TURN_TIMEOUT") or "").strip()
    if raw.isdigit():
        return float(int(raw) + 120)
    return 1920.0


def auth_headers() -> dict[str, str]:
    api_key = (os.environ.get("TARS_API_KEY") or "").strip()
    if api_key:
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def server_reachable(base_url: str) -> bool:
    try:
        req = urllib.request.Request(f"{base_url}/api/health", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except (OSError, http.client.HTTPException):
        return False


def format_http_error_body(body: str) -> str:
    try:
        parsed = json.loads(body)
    except ValueError:
        return body.strip()[:500]
    if isinstance(parsed, dict):
        for key in ("assistant_text", "message", "error", "detail"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return body.strip()[:500]


def cancel_remote_turn(base_url: str, session_id: str | None) -> tuple[bool, str]:
    if not session_id:
        return False, "session ID not yet assigned"
    quoted = urllib.parse.quote(session_id, safe="")
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(
                f"{base_url}/api/sessions/{quoted}/cancel",
                headers=auth_headers(),
            )
    except httpx.HTTPError as exc:
        return False, str(exc)
    if 200 <= resp.status_code < 300:
        return True, ""
    detail = format_http_error_body(resp.text)
    return False, f"HTTP {resp.status_code}: {detail}" if detail else f"HTTP {resp.status_code}"


def fetch_session_approval(
    base_url: str, session_id: str, workspace_dir: str,
) -> tuple[dict | None, str | None]:
    """Validate an existing session without minting a new one, and return any pending approval."""
    quoted = urllib.parse.quote(session_id, safe="")
    try:
        with httpx.Client(timeout=5.0) as client:
            check = client.get(
                f"{base_url}/api/sessions/{quoted}/state",
                headers=auth_headers(),
            )
            if check.status_code == 404:
                return None, f"Session '{session_id}' not found on server."
            if check.status_code in {401, 403}:
                return None, f"Not authorized to resume session '{session_id}' (HTTP {check.status_code})."
            if check.status_code >= 400:
                detail = format_http_error_body(check.text)
                return None, f"Failed to inspect session '{session_id}' (HTTP {check.status_code}): {detail}"

            resp = client.get(
                f"{base_url}/api/state",
                params={"session_id": session_id},
                headers=auth_headers(),
            )
            if resp.status_code >= 400:
                detail = format_http_error_body(resp.text)
                return None, f"Failed to load session '{session_id}' (HTTP {resp.status_code}): {detail}"
            data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"Failed to inspect session '{session_id}': {exc}"

    if not isinstance(data, dict) or data.get("session_id") != session_id:
        return None, f"Server did not return state for session '{session_id}'."

    session_wd = str(data.get("working_dir") or "").strip()
    if session_wd and os.path.realpath(session_wd) != os.path.realpath(workspace_dir):
        return (
            None,
            f"Session '{session_id}' belongs to workspace '{session_wd}', not '{workspace_dir}'. "
            f"Pass -p '{session_wd}' or start a new session.",
        )

    history = data.get("history") or []
    if not isinstance(history, list) or not history:
        return None, None
    last = history[-1]
    if not isinstance(last, dict) or last.get("role") != "assistant":
        return None, None
    extras = last.get("extras") or {}
    kind = extras.get("approval")
    uid = last.get("turn_uid")
    if kind == "tool" and data.get("pending") == "pending_tool" and isinstance(uid, str) and uid:
        return {"kind": "tool", "target": uid}, None
    if kind == "plan" and isinstance(uid, str) and uid:
        return {"kind": "plan", "target": uid}, None
    return None, None


def iter_sse_events(response: httpx.Response):
    event_name = "message"
    data_lines: list[str] = []
    for raw_line in response.iter_lines():
        line = raw_line.rstrip("\r")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
                data_lines = []
            event_name = "message"
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            val = line[6:]
            event_name = (val[1:] if val.startswith(" ") else val).strip() or "message"
        elif line.startswith("data:"):
            val = line[5:]
            data_lines.append(val[1:] if val.startswith(" ") else val)


def _done_payload_has_error(payload: dict[str, Any]) -> bool:
    if payload.get("ok") is False:
        return True
    err = payload.get("error")
    if isinstance(err, str) and err.strip():
        return True
    if err and not isinstance(err, bool):
        return True
    text = str(payload.get("text") or payload.get("assistant_text") or "").lstrip()
    return text.startswith("ERROR:")


def stream_turn(
    console: Console,
    *,
    base_url: str,
    user_text: str,
    session_id: str | None,
    workspace_dir: str,
    mode: str = "auto",
    approval: dict | None = None,
) -> tuple[dict[str, Any], bool]:
    """Stream one turn over POST /api/chat/stream, rendering live progress.

    Returns (result_payload, had_error).
    """
    form_data: dict[str, str] = {
        "message": "" if approval is not None else user_text,
        "workspace_dir": os.path.abspath(workspace_dir),
        "session_id": session_id or "",
        "mode": mode,
    }
    if approval is not None:
        form_data["approval"] = json.dumps(approval)

    active_sid = session_id
    had_new_session = not bool(session_id)
    commentary_id: str | None = None
    commentary_open = False
    final_payload: dict[str, Any] = {}
    received_terminal = False
    had_error = False

    def _close_commentary() -> None:
        nonlocal commentary_open
        if commentary_open:
            sys.stdout.write("\n")
            sys.stdout.flush()
            commentary_open = False

    def _record_sid(candidate: Any) -> None:
        nonlocal active_sid, had_new_session
        if isinstance(candidate, str) and candidate:
            active_sid = candidate
            if had_new_session:
                console.print("[dim]Session:[/dim] ", end="")
                console.print(candidate, style="dim", markup=False, highlight=False)
                had_new_session = False

    timeout = httpx.Timeout(
        connect=10.0, read=http_turn_timeout_seconds(), write=30.0, pool=10.0,
    )
    try:
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "POST",
                f"{base_url}/api/chat/stream",
                data=form_data,
                headers=auth_headers(),
            ) as resp:
                if resp.status_code >= 400:
                    body = resp.read().decode(errors="replace")
                    console.print(f"[red]Server error ({resp.status_code}):[/red] ", end="")
                    console.print(format_http_error_body(body), markup=False, highlight=False)
                    return {"session_id": active_sid}, True

                for event, raw_data in iter_sse_events(resp):
                    try:
                        payload = json.loads(raw_data)
                    except ValueError as exc:
                        _close_commentary()
                        console.print("[red]Error:[/red] ", end="")
                        console.print(
                            f"Malformed SSE payload for '{event}': {exc}",
                            markup=False,
                            highlight=False,
                        )
                        had_error = True
                        continue
                    if not isinstance(payload, dict):
                        continue

                    if event == "admission_progress":
                        _record_sid(payload.get("session_id"))
                        line = str(payload.get("text") or "").strip()
                        if line:
                            _close_commentary()
                            console.print(f"  ▸ {line}", style="dim", markup=False, highlight=False)
                    elif event == "turn_accepted":
                        _record_sid(payload.get("session_id"))
                    elif event == "progress":
                        line = str(payload.get("text") or "").strip()
                        if not line or line.startswith("Thinking •") or (
                            commentary_open and line.startswith("Thinking")
                        ):
                            continue
                        _close_commentary()
                        console.print(f"  ▸ {line}", style="dim", markup=False, highlight=False)
                    elif event == "commentary":
                        cid = str(payload.get("id") or "")
                        delta = str(payload.get("delta") or "")
                        if delta:
                            if cid != commentary_id:
                                _close_commentary()
                                commentary_id = cid
                                sys.stdout.write("  ")
                            sys.stdout.write(delta)
                            sys.stdout.flush()
                            commentary_open = True
                    elif event == "error":
                        _close_commentary()
                        _record_sid(payload.get("session_id"))
                        text = str(payload.get("text") or "Turn failed.")
                        console.print("[red]Error:[/red] ", end="")
                        console.print(text, markup=False, highlight=False)
                        final_payload = {**payload, "session_id": active_sid}
                        received_terminal = True
                        had_error = True
                    elif event == "done":
                        _close_commentary()
                        _record_sid(payload.get("session_id"))
                        final_payload = {**payload, "session_id": active_sid}
                        received_terminal = True
                        if _done_payload_has_error(payload):
                            err_text = str(
                                payload.get("text")
                                or payload.get("assistant_text")
                                or payload.get("error")
                                or "Turn failed."
                            ).strip()
                            console.print("[red]Error:[/red] ", end="")
                            console.print(err_text, markup=False, highlight=False)
                            had_error = True
    except KeyboardInterrupt:
        _close_commentary()
        cancelled, detail = cancel_remote_turn(base_url, active_sid)
        if cancelled:
            console.print("\n[yellow]Turn cancelled.[/yellow]")
        else:
            console.print("\n[yellow]Turn interrupted locally; cancellation unconfirmed:[/yellow] ", end="")
            console.print(detail, markup=False, highlight=False)
        return {"session_id": active_sid, "cancelled": True}, True
    finally:
        _close_commentary()

    if not received_terminal and not had_error:
        console.print(
            "[red]Error:[/red] Stream ended before the turn completed.",
        )
        had_error = True
    if "session_id" not in final_payload and active_sid:
        final_payload["session_id"] = active_sid
    return final_payload, had_error
