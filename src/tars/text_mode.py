from __future__ import annotations

import http.client
import json
import os
import secrets
import sys
import traceback
import urllib.parse
import urllib.request
import uuid
from typing import Any

import httpx
from rich.console import Console

from tars.utils import normalize

_DEFAULT_SERVER = "http://127.0.0.1:8787"
_VALID_MODES = ("auto", "execute", "plan", "investigate")
_CLI_DECISIONS = {"/approve": "approve", "/reject": "reject"}


def _server_url() -> str:
    return (os.environ.get("TARS_SERVER_URL") or _DEFAULT_SERVER).rstrip("/")


def _http_turn_timeout_seconds() -> float:
    """Must exceed server _turn_timeout_seconds (default 1800) so the client does not abort first."""
    raw = (os.environ.get("TARS_TURN_TIMEOUT") or "").strip()
    if raw.isdigit():
        return float(int(raw) + 120)
    return 1920.0


def _auth_headers() -> dict[str, str]:
    api_key = (os.environ.get("TARS_API_KEY") or "").strip()
    if api_key:
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def _server_reachable(base_url: str) -> bool:
    try:
        req = urllib.request.Request(f"{base_url}/api/health", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except (OSError, http.client.HTTPException):
        return False


def _cancel_remote_turn(base_url: str, session_id: str | None) -> None:
    if not session_id:
        return
    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(
                f"{base_url}/api/sessions/{urllib.parse.quote(session_id)}/cancel",
                headers=_auth_headers(),
            )
    except httpx.HTTPError:
        return


def _fetch_pending_approval(base_url: str, session_id: str, workspace_dir: str) -> dict | None:
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(
                f"{base_url}/api/state",
                params={"session_id": session_id, "workspace_dir": workspace_dir},
                headers=_auth_headers(),
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
    except (httpx.HTTPError, ValueError):
        return None
    for msg in reversed(data.get("history") or []):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        extras = msg.get("extras") or {}
        kind = extras.get("approval")
        uid = msg.get("turn_uid")
        if kind in {"plan", "tool"} and isinstance(uid, str) and uid:
            return {"kind": kind, "target": uid}
        return None
    return None


def _iter_sse_events(response: httpx.Response):
    event_name = "message"
    data_lines: list[str] = []
    for raw_line in response.iter_lines():
        line = raw_line.rstrip("\r")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
                event_name = "message"
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        yield event_name, "\n".join(data_lines)


def _format_http_error_body(body: str) -> str:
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


def _stream_turn(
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
    had_error = False

    def _close_commentary() -> None:
        nonlocal commentary_open
        if commentary_open:
            sys.stdout.write("\n")
            sys.stdout.flush()
            commentary_open = False

    timeout = httpx.Timeout(connect=10.0, read=_http_turn_timeout_seconds(), write=30.0, pool=10.0)
    try:
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "POST",
                f"{base_url}/api/chat/stream",
                data=form_data,
                headers=_auth_headers(),
            ) as resp:
                if resp.status_code >= 400:
                    body = resp.read().decode(errors="replace")
                    console.print(
                        f"[red]Server error ({resp.status_code}):[/red] ",
                        end="",
                    )
                    console.print(_format_http_error_body(body), markup=False, highlight=False)
                    return {"session_id": active_sid}, True

                for event, raw_data in _iter_sse_events(resp):
                    try:
                        payload = json.loads(raw_data)
                    except ValueError:
                        continue
                    if not isinstance(payload, dict):
                        continue

                    if event == "turn_accepted":
                        sid = payload.get("session_id")
                        if isinstance(sid, str) and sid:
                            active_sid = sid
                            if had_new_session:
                                console.print(f"[dim]Session: {sid}[/dim]")
                                had_new_session = False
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
                        text = str(payload.get("text") or "Turn failed.")
                        console.print("[red]Error:[/red] ", end="")
                        console.print(text, markup=False, highlight=False)
                        final_payload = {**payload, "session_id": active_sid}
                        had_error = True
                    elif event == "done":
                        _close_commentary()
                        sid = payload.get("session_id")
                        if isinstance(sid, str) and sid:
                            active_sid = sid
                        final_payload = {**payload, "session_id": active_sid}
    except KeyboardInterrupt:
        _close_commentary()
        _cancel_remote_turn(base_url, active_sid)
        console.print("\n[yellow]Turn cancelled.[/yellow]")
        return {"session_id": active_sid, "cancelled": True}, True
    finally:
        _close_commentary()

    if "session_id" not in final_payload and active_sid:
        final_payload["session_id"] = active_sid
    return final_payload, had_error


def _cli_approval(text: str, pending: dict | None) -> dict | None:
    """Bind the explicit /approve or /reject command to the pending item it answers."""
    decision = _CLI_DECISIONS.get(text)
    if decision is None:
        return None
    if pending is None:
        raise ValueError("Nothing is awaiting approval.")
    return {**pending, "decision": decision}


def _print_reply(console: Console, text: str, reply: dict) -> dict | None:
    uid = reply.get("turn_uid")
    kind = reply.get("approval")
    if text and kind in {"plan", "tool"} and isinstance(uid, str) and uid:
        console.print(text, markup=False, highlight=False, emoji=False)
        console.print(f"[dim]Type /approve or /reject for this {kind}.[/dim]")
        return {"kind": kind, "target": uid}
    if text:
        console.print(text, markup=False, highlight=False, emoji=False)
    questions = reply.get("questions")
    if isinstance(questions, list) and questions:
        for idx, q in enumerate(questions, 1):
            if isinstance(q, dict):
                prompt = str(q.get("question") or q.get("prompt") or "").strip()
                if prompt:
                    console.print(f"[cyan]Q{idx}:[/cyan] ", end="")
                    console.print(prompt, markup=False, highlight=False)
    return None


def _print_help(console: Console) -> None:
    console.print(
        "[bold]Commands[/bold]\n"
        "  /help                         Show this help\n"
        "  /session                      Show current session ID and workspace\n"
        "  /new                          Start a fresh session\n"
        "  /mode <auto|execute|plan|investigate>  Show or set turn mode\n"
        "  /approve, /reject             Respond to a pending plan/tool approval\n"
        "  /exit, /quit                  Exit TARS\n"
        "[dim]Multi-line input: end a line with '\\' or wrap a block with '\"\"\"'.[/dim]"
    )


def _read_prompt() -> str:
    first = input("> ")
    stripped = first.strip()
    if stripped == '"""':
        lines: list[str] = []
        while True:
            nxt = input("... ")
            if nxt.strip() == '"""':
                break
            lines.append(nxt)
        return "\n".join(lines).strip()
    if first.endswith("\\"):
        lines = [first[:-1]]
        while True:
            nxt = input("... ")
            if nxt.endswith("\\"):
                lines.append(nxt[:-1])
            else:
                lines.append(nxt)
                break
        return "\n".join(lines).strip()
    return stripped


def _enable_readline() -> None:
    if not sys.stdin.isatty():
        return
    try:
        import readline  # noqa: F401
    except ImportError:
        return


def _handle_slash_command(
    console: Console,
    text: str,
    *,
    session_id: str | None,
    working_dir: str,
    mode: str,
) -> tuple[bool, str | None, str]:
    """Handle built-in terminal commands. Returns (handled, session_id, mode)."""
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/help":
        _print_help(console)
        return True, session_id, mode
    if cmd in {"/exit", "/quit"}:
        raise SystemExit(0)
    if cmd == "/session":
        console.print(f"Session: {session_id or '(not started yet)'}")
        console.print(f"Workspace: {os.path.abspath(working_dir)}")
        console.print(f"Mode: {mode}")
        return True, session_id, mode
    if cmd == "/new":
        console.print("[dim]Started a new session.[/dim]")
        return True, None, mode
    if cmd == "/mode":
        if not arg:
            console.print(f"Current mode: {mode} (valid: {', '.join(_VALID_MODES)})")
            return True, session_id, mode
        target = arg.lower()
        if target not in _VALID_MODES:
            console.print(f"[red]Invalid mode '{arg}'.[/red] Valid: {', '.join(_VALID_MODES)}")
            return True, session_id, mode
        console.print(f"[dim]Mode set to {target}.[/dim]")
        return True, session_id, target
    return False, session_id, mode


def _make_console() -> Console:
    return Console(soft_wrap=not sys.stdout.isatty())


def _run_client_mode(
    *,
    base_url: str,
    working_dir: str,
    session_id: str | None = None,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    console = _make_console()
    abs_wd = os.path.abspath(working_dir)
    if mode not in _VALID_MODES:
        console.print(f"[red]Invalid mode '{mode}'.[/red] Valid: {', '.join(_VALID_MODES)}")
        raise SystemExit(1)

    pending_approval: dict | None = (
        _fetch_pending_approval(base_url, session_id, abs_wd) if session_id else None
    )

    if one_shot_message is not None:
        user_text = one_shot_message.strip()
        if not user_text:
            console.print("[red]Error:[/red] Message is empty.")
            raise SystemExit(1)
        try:
            approval = _cli_approval(user_text, pending_approval)
        except ValueError as error:
            console.print(str(error), markup=False)
            raise SystemExit(1) from error
        result, had_error = _stream_turn(
            console,
            base_url=base_url,
            user_text=user_text,
            session_id=session_id,
            workspace_dir=abs_wd,
            mode=mode,
            approval=approval,
        )
        if result.get("cancelled"):
            raise SystemExit(130)
        out = str(result.get("text") or result.get("assistant_text") or "").strip()
        if out and not had_error:
            _print_reply(console, out, result)
        if had_error:
            raise SystemExit(1)
        return

    _enable_readline()
    console.print(f"[bold green]TARS[/bold green] (connected to {base_url})")
    console.print(f"[dim]Workspace: {abs_wd}[/dim]")
    if session_id:
        console.print(f"[dim]Resuming session: {session_id}[/dim]")
    console.print("[dim]Type your request, /help for commands, Ctrl+C to exit.[/dim]")

    while True:
        try:
            user_text = _read_prompt()
            if not user_text:
                continue

            norm = normalize(user_text)
            if norm in {"exit", "quit"} and not user_text.startswith("/"):
                raise SystemExit(0)

            handled, new_sid, mode = _handle_slash_command(
                console, user_text, session_id=session_id, working_dir=abs_wd, mode=mode,
            )
            if handled:
                if new_sid != session_id:
                    session_id = new_sid
                    pending_approval = None
                continue

            try:
                approval = _cli_approval(user_text, pending_approval)
            except ValueError as error:
                console.print(str(error), markup=False)
                continue

            result, had_error = _stream_turn(
                console,
                base_url=base_url,
                user_text=user_text,
                session_id=session_id,
                workspace_dir=abs_wd,
                mode=mode,
                approval=approval,
            )
            session_id = result.get("session_id") or session_id
            if had_error:
                continue

            out = str(result.get("text") or result.get("assistant_text") or "").strip()
            pending_approval = _print_reply(console, out, result)
        except EOFError:
            raise SystemExit(0)
        except httpx.ConnectError as e:
            console.print(f"[red]Connection lost:[/red] {e}")
            console.print("[dim]Is 'tars serve' still running?[/dim]")
        except httpx.HTTPError as e:
            console.print(f"[red]HTTP error:[/red] {e}")
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            console.print(f"[red]ERROR:[/red] {e}")


def _run_standalone_mode(
    *,
    working_dir: str,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    from tars.execution_approval import bind_approval_transition, capture_approval_transition
    from tars.hooks import load_plugins
    from tars.server.chat_state import (
        _append_assistant,
        _apply_user_message,
        _new_state,
        approve_pending_plan,
        pending_plan_approval_error,
    )
    from tars.server.confirmation import (
        approval_command_message,
        parse_approval_decision,
        resolve_approval,
    )
    from tars.server.repository_context import pin_turn_repository
    from tars.server.stream_terminal import last_assistant_terminal_payload
    from tars.telemetry import get_tracer, setup_otel
    from tars.turn import concise_exception, run_turn
    from tars.utils import append_recent_context_block

    setup_otel(
        os.environ.get("OTEL_SERVICE_NAME") or "tars",
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or None,
    )
    tracer = get_tracer()

    state = _new_state(working_dir=working_dir)
    state["session_id"] = secrets.token_urlsafe(18)
    pending_approval: dict | None = None

    load_plugins(working_dir)

    console = _make_console()
    if one_shot_message is None:
        _enable_readline()
        console.print("[bold green]TARS[/bold green] (standalone mode)")
        console.print(f"[dim]Workspace: {os.path.abspath(working_dir)}[/dim]")
        console.print("[dim]Type your request, /help for commands, Ctrl+C to exit.[/dim]")

    while True:
        try:
            with tracer.start_as_current_span("tars.turn") as span:
                if one_shot_message is not None:
                    user_text = one_shot_message.strip()
                    if not user_text:
                        console.print("[red]Error:[/red] Message is empty.")
                        raise SystemExit(1)
                else:
                    user_text = _read_prompt()
                    if not user_text:
                        continue

                    norm = normalize(user_text)
                    if norm in {"exit", "quit"} and not user_text.startswith("/"):
                        raise SystemExit(0)

                    handled, new_sid, mode = _handle_slash_command(
                        console,
                        user_text,
                        session_id=state["session_id"],
                        working_dir=working_dir,
                        mode=mode,
                    )
                    if handled:
                        if new_sid is None:
                            state = _new_state(working_dir=working_dir)
                            state["session_id"] = secrets.token_urlsafe(18)
                            pending_approval = None
                        continue

                try:
                    approval = parse_approval_decision(_cli_approval(user_text, pending_approval))
                    approval_kind = resolve_approval(state, approval, "" if approval else user_text)
                    if approval_kind == "plan" and (plan_error := pending_plan_approval_error(state)):
                        raise ValueError(plan_error)
                except ValueError as error:
                    console.print(str(error), markup=False)
                    if one_shot_message is not None:
                        raise SystemExit(1) from error
                    continue
                if approval_kind is not None:
                    user_text = approval_command_message(approval_kind)
                    if approval_kind in {"plan", "tool"}:
                        state["_mode"] = "execute"
                elif mode != "auto":
                    state["_mode"] = mode
                pin_turn_repository(state)
                approval_transition = capture_approval_transition(
                    state, owner_id=state["user_id"], user_text=user_text,
                )
                _apply_user_message(state, user_text, [])
                state["_turn_token"] = str(uuid.uuid4())
                bind_approval_transition(state, approval_transition)
                if approval_kind == "plan" and not approve_pending_plan(state):
                    raise RuntimeError("The pending plan changed before it could be approved.")
                decision = run_turn(state, user_text)

                if decision:
                    span.set_attribute("intent", decision.action)
                    if decision.action == "end":
                        raise SystemExit(0)

                out = (state.get("assistant_text") or "").strip()
                pending_approval = None
                if out:
                    display = append_recent_context_block(out, state["history"])
                    _append_assistant(state)
                    reply = last_assistant_terminal_payload(
                        state=state, session_id="", sessions=[], turn_id=state["_current_turn_id"],
                    ) or {}
                    if reply.get("approval") in {"plan", "tool"}:
                        display = reply["text"]
                    pending_approval = _print_reply(console, display, reply)
                if one_shot_message is not None:
                    return
        except EOFError:
            raise SystemExit(0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            full_tb = traceback.format_exc()
            state["last_exception"] = concise_exception(full_tb)
            console.print(f"[red]ERROR:[/red] {e}")
            if one_shot_message is not None:
                raise SystemExit(1) from e


def run_text_session(
    *,
    working_dir: str,
    session_id: str | None = None,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    base_url = _server_url()
    if _server_reachable(base_url):
        _run_client_mode(
            base_url=base_url,
            working_dir=working_dir,
            session_id=session_id,
            one_shot_message=one_shot_message,
            mode=mode,
        )
    else:
        console = Console()
        if session_id:
            console.print(
                f"[red]Error:[/red] Cannot resume session '{session_id}' without a running server "
                f"at {base_url}. Start it with: tars serve"
            )
            raise SystemExit(1)
        console.print("[dim]No running server found, starting standalone mode.[/dim]")
        console.print(
            "[dim]Tip: run 'tars serve' to keep sessions in a shared backend "
            "(editor, API and channels).[/dim]"
        )
        _run_standalone_mode(
            working_dir=working_dir,
            one_shot_message=one_shot_message,
            mode=mode,
        )
