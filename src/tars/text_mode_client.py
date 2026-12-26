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


def http_turn_timeout_seconds() -> float | None:
    """Read timeout for server requests; `0` waits without a limit."""
    raw = (os.environ.get("TARS_TURN_TIMEOUT") or "").strip()
    if raw == "0":
        return None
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


def start_model_session(base_url: str, workspace_dir: str, model: str) -> str:
    """Create a session the same way the desktop app does."""
    try:
        response = httpx.post(
            f"{base_url}/api/sessions/new",
            json={"workspace_dir": workspace_dir, "model": model},
            headers=auth_headers(),
            timeout=http_turn_timeout_seconds(),
        )
        if not response.is_success:
            detail = format_http_error_body(response.text)
            raise SystemExit(f"Cannot start {model} (HTTP {response.status_code}): {detail}")
        result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SystemExit(f"Cannot confirm a session with {model}: {exc}") from exc
    if isinstance(result, dict) and result.get("ok") is True and result.get("model") == model:
        sid = result.get("session_id")
        if isinstance(sid, str) and sid.strip():
            return sid
    raise SystemExit(f"Backend did not confirm a session with {model}. No turn was sent.")


def cancel_remote_turn(base_url: str, session_id: str | None, turn_uid: str | None) -> tuple[bool, str]:
    if not session_id or not turn_uid:
        return False, "no accepted turn identity; check the session before resubmitting"
    quoted = urllib.parse.quote(session_id, safe="")
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(
                f"{base_url}/api/sessions/{quoted}/cancel",
                headers={**auth_headers(), "X-TARS-Turn-UID": turn_uid},
            )
    except httpx.HTTPError as exc:
        return False, str(exc)
    if 200 <= resp.status_code < 300:
        try:
            result = resp.json()
        except ValueError:
            return False, "invalid cancellation response"
        if isinstance(result, dict) and result.get("cancellation_requested") is True:
            return True, ""
        return False, "turn was not running"
    detail = format_http_error_body(resp.text)
    return False, f"HTTP {resp.status_code}: {detail}" if detail else f"HTTP {resp.status_code}"


def fetch_session_approval(
    base_url: str, session_id: str, workspace_dir: str,
) -> tuple[dict | None, str | None]:
    """Validate an existing session via server repository scoping and read any pending approval."""
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(
                f"{base_url}/api/sessions/select",
                json={"session_id": session_id, "workspace_dir": workspace_dir},
                headers=auth_headers(),
            )
            if resp.status_code == 404:
                return None, f"Session '{session_id}' not found on server."
            if resp.status_code in {401, 403}:
                try:
                    err_body = resp.json()
                except ValueError:
                    err_body = {}
                if isinstance(err_body, dict) and err_body.get("owner_mismatch") is False:
                    return (
                        None,
                        f"Session '{session_id}' belongs to a different repository/workspace "
                        f"than '{workspace_dir}'. Pass -p with the session's workspace or omit -s.",
                    )
                return (
                    None,
                    f"Not authorized to resume session '{session_id}' (HTTP {resp.status_code}).",
                )
            if resp.status_code >= 400:
                detail = format_http_error_body(resp.text)
                return (
                    None,
                    f"Failed to load session '{session_id}' (HTTP {resp.status_code}): {detail}",
                )
            data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"Failed to inspect session '{session_id}': {exc}"

    if not isinstance(data, dict) or data.get("session_id") != session_id:
        return None, f"Server did not return state for session '{session_id}'."

    history = data.get("history") or []
    if not isinstance(history, list) or not history:
        return None, None
    last = history[-1]
    if not isinstance(last, dict) or last.get("role") != "assistant":
        return None, None
    extras = last.get("extras") or {}
    kind = extras.get("approval")
    uid = last.get("turn_uid")
    if kind in {"tool", "plan"} and isinstance(uid, str) and uid:
        return {"kind": kind, "target": uid, "always_folders": extras.get("always_folders", [])}, None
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
    if err:
        return True
    if payload.get("rejected_queued_message_id"):
        return True
    return False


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
    accepted_uid = None
    had_new_session = not bool(session_id)
    commentary_id: str | None = None
    commentary_open = False
    final_payload: dict[str, Any] = {}
    received_terminal = False
    admitted = False
    done_error = False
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
                    return {
                        "session_id": active_sid,
                        "http_status": resp.status_code,
                        "admitted": False,
                    }, True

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
                        admitted = True
                        _record_sid(payload.get("session_id"))
                        line = str(payload.get("text") or "").strip()
                        if line:
                            _close_commentary()
                            console.print(f"  ▸ {line}", style="dim", markup=False, highlight=False)
                    elif event == "turn_accepted":
                        admitted = True
                        _record_sid(payload.get("session_id"))
                        accepted_uid = payload.get("turn_uid")
                    elif event == "progress":
                        admitted = True
                        line = str(payload.get("text") or "").strip()
                        if not line or line.startswith("Thinking •") or (
                            commentary_open and line.startswith("Thinking")
                        ):
                            continue
                        _close_commentary()
                        console.print(f"  ▸ {line}", style="dim", markup=False, highlight=False)
                    elif event == "commentary":
                        admitted = True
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
                            done_error = True
                            had_error = True
    except httpx.HTTPError as exc:
        if not admitted:
            raise
        _close_commentary()
        console.print(f"Stream lost: {exc}. Check the session before resubmitting.", style="red", markup=False)
        return {"session_id": active_sid, "admitted": True}, True
    except KeyboardInterrupt:
        _close_commentary()
        cancelled, detail = cancel_remote_turn(base_url, active_sid, accepted_uid)
        if cancelled:
            console.print("\n[yellow]Cancellation requested. External actions may have completed.[/yellow]")
        else:
            console.print("\n[yellow]Turn interrupted locally; cancellation unconfirmed:[/yellow] ", end="")
            console.print(detail, markup=False, highlight=False)
        return {"session_id": active_sid, "cancelled": True, "admitted": admitted}, True
    finally:
        _close_commentary()

    if not received_terminal and not had_error:
        console.print(
            "[red]Error:[/red] Stream ended early. Check the session before resubmitting.",
        )
        had_error = True
    if "session_id" not in final_payload and active_sid:
        final_payload["session_id"] = active_sid
    final_payload["admitted"] = admitted
    if done_error:
        final_payload["done_error"] = True
    return final_payload, had_error
