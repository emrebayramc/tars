import http.client
import json
import os
import secrets
import traceback
import urllib.error
import urllib.request
import uuid

from rich.console import Console

from tars.utils import normalize

_DEFAULT_SERVER = "http://127.0.0.1:8787"


def _server_url() -> str:
    return os.environ.get("TARS_SERVER_URL") or _DEFAULT_SERVER


def _http_turn_timeout_seconds() -> float:
    """Must exceed server _turn_timeout_seconds (default 1800) so the client does not abort first."""
    raw = (os.environ.get("TARS_TURN_TIMEOUT") or "").strip()
    if raw.isdigit():
        return float(int(raw) + 120)
    return 1920.0


def _server_reachable(base_url: str) -> bool:
    try:
        req = urllib.request.Request(f"{base_url}/api/health", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except (OSError, http.client.HTTPException):
        return False


def _send_turn(
    base_url: str, user_text: str, session_id: str | None, workspace_dir: str,
    approval: dict | None = None,
) -> dict:
    body = {"user_text": user_text, "session_id": session_id, "workspace_dir": workspace_dir}
    if approval is not None:
        body = {**body, "user_text": "", "approval": approval}
    headers = {"Content-Type": "application/json"}
    api_key = (os.environ.get("TARS_API_KEY") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        f"{base_url}/api/turn",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=_http_turn_timeout_seconds()) as resp:
        return json.loads(resp.read())


_CLI_DECISIONS = {"/approve": "approve", "/reject": "reject"}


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
        console.print(text)
    return None


def _run_client_mode(*, base_url: str, working_dir: str) -> None:
    console = Console()
    console.print(f"[bold green]TARS[/bold green] (connected to {base_url})")
    console.print("[dim]Type your request. Ctrl+C to exit.[/dim]")

    session_id: str | None = None
    pending_approval: dict | None = None

    while True:
        try:
            user_text = input("> ").strip()
            if not user_text:
                continue

            norm = normalize(user_text)
            if norm in {"exit", "quit"}:
                raise SystemExit(0)

            try:
                approval = _cli_approval(user_text, pending_approval)
            except ValueError as error:
                console.print(str(error), markup=False)
                continue
            result = _send_turn(
                base_url, "" if approval else user_text, session_id,
                os.path.abspath(working_dir), approval,
            )
            session_id = result.get("session_id") or session_id

            intent = result.get("intent") or ""
            if intent == "end":
                raise SystemExit(0)

            out = (result.get("assistant_text") or "").strip()
            review = (result.get("review_text") or "").strip()
            pending_approval = _print_reply(console, out, result)
            if review:
                console.print(f"[dim]Review: {review}[/dim]")
        except EOFError:
            raise SystemExit(0)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            console.print(f"[red]Server error ({e.code}):[/red] {body[:500]}")
        except urllib.error.URLError as e:
            console.print(f"[red]Connection lost:[/red] {e.reason}")
            console.print("[dim]Is 'tars serve' still running?[/dim]")
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            console.print(f"[red]ERROR:[/red] {e}")


def _run_standalone_mode(*, working_dir: str) -> None:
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

    console = Console()
    console.print("[bold green]TARS[/bold green] (standalone mode)")
    console.print("[dim]Type your request. Ctrl+C to exit.[/dim]")

    while True:
        try:
            with tracer.start_as_current_span("tars.turn") as span:
                user_text = input("> ").strip()
                if not user_text:
                    continue

                norm = normalize(user_text)
                if norm in {"exit", "quit"}:
                    raise SystemExit(0)

                try:
                    approval = parse_approval_decision(_cli_approval(user_text, pending_approval))
                    approval_kind = resolve_approval(state, approval, "" if approval else user_text)
                    if approval_kind == "plan" and (plan_error := pending_plan_approval_error(state)):
                        raise ValueError(plan_error)
                except ValueError as error:
                    console.print(str(error), markup=False)
                    continue
                if approval_kind is not None:
                    user_text = approval_command_message(approval_kind)
                    if approval_kind in {"plan", "tool"}:
                        state["_mode"] = "execute"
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
        except EOFError:
            raise SystemExit(0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            full_tb = traceback.format_exc()
            state["last_exception"] = concise_exception(full_tb)
            console.print(f"[red]ERROR:[/red] {e}")


def run_text_session(*, working_dir: str) -> None:
    base_url = _server_url()
    if _server_reachable(base_url):
        _run_client_mode(base_url=base_url, working_dir=working_dir)
    else:
        console = Console()
        console.print("[dim]No running server found, starting standalone mode.[/dim]")
        console.print("[dim]Tip: run 'tars serve' to keep sessions in a shared backend "
                      "(editor, API and channels).[/dim]")
        _run_standalone_mode(working_dir=working_dir)
