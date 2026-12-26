"""Interactive and one-shot terminal client for TARS."""
from __future__ import annotations

import os
import secrets
import sys
import traceback
import uuid
from typing import Any

import httpx
from rich.console import Console

from tars.chat_modes import AUTO_CHAT_MODE, normalize_chat_mode, resolve_chat_mode
from tars.text_mode_client import (
    fetch_session_approval,
    server_reachable,
    server_url,
    start_model_session,
    stream_turn,
)
from tars.utils import normalize

_VALID_MODES = ("auto", "execute", "plan", "investigate")
_CLI_DECISIONS = {"/approve": "approve", "/always": "always", "/reject": "reject"}


def _cli_approval(text: str, pending: dict | None) -> dict | None:
    """Bind the explicit /approve, /always or /reject command to the pending item it answers."""
    decision = _CLI_DECISIONS.get(text)
    if decision is None:
        return None
    if pending is None:
        raise ValueError("Nothing is awaiting approval.")
    if decision == "always" and not pending["always_folders"]:
        raise ValueError("Nothing can always be allowed here. Type /approve or /reject.")
    return {"kind": pending["kind"], "target": pending["target"], "decision": decision}


def _print_questions(console: Console, questions: Any) -> None:
    if not isinstance(questions, list) or not questions:
        return
    for idx, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            continue
        prompt = str(q.get("question") or q.get("prompt") or "").strip()
        if prompt:
            console.print(f"[cyan]Q{idx}:[/cyan] ", end="")
            console.print(prompt, markup=False, highlight=False)
        options = q.get("options")
        if isinstance(options, list):
            for opt in options:
                if not isinstance(opt, dict):
                    continue
                opt_id = str(opt.get("id") or "").strip()
                label = str(opt.get("label") or opt.get("text") or "").strip()
                if opt_id and label and opt_id.lower() != label.lower():
                    line = f"  - {opt_id}: {label}"
                else:
                    line = f"  - {label or opt_id}"
                if line.strip() != "-":
                    console.print(line, style="dim", markup=False, highlight=False)


def _print_reply(console: Console, text: str, reply: dict) -> dict | None:
    uid = reply.get("turn_uid")
    kind = reply.get("approval")
    if text and kind in {"plan", "tool"} and isinstance(uid, str) and uid:
        console.print(text, markup=False, highlight=False, emoji=False)
        folders = reply.get("always_folders") or []
        console.print(f"[dim]Type /approve or /reject for this {kind}.[/dim]")
        if folders:
            console.print(
                f"Type /always to approve and always allow changes in {', '.join(folders)}.",
                style="dim", markup=False, highlight=False,
            )
        return {"kind": kind, "target": uid, "always_folders": folders}
    if text:
        console.print(text, markup=False, highlight=False, emoji=False)
    _print_questions(console, reply.get("questions"))
    return None


def _print_recent_context(console: Console, history: list[dict[str, Any]]) -> None:
    pairs: list[tuple[str, str]] = []
    pending_assistant: str | None = None
    for entry in reversed(history):
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        content = " ".join(str(entry.get("content") or "").split())[:100]
        if not content:
            continue
        if role == "assistant":
            if pending_assistant is not None:
                pairs.append(("", pending_assistant))
            pending_assistant = content
        elif role == "user":
            pairs.append((content, pending_assistant or ""))
            pending_assistant = None
        if len(pairs) >= 3:
            break
    if pending_assistant is not None and len(pairs) < 3:
        pairs.append(("", pending_assistant))
    if not pairs:
        return
    pairs.reverse()
    console.print("\nContext", style="dim", markup=False, highlight=False)
    for user_line, asst_line in pairs:
        if user_line:
            console.print(f"U: {user_line}", style="dim", markup=False, highlight=False)
        if asst_line:
            console.print(f"A: {asst_line}", style="dim", markup=False, highlight=False)


def _print_help(console: Console) -> None:
    console.print(
        "[bold]Commands[/bold]\n"
        "  /help                         Show this help\n"
        "  /session                      Show current session ID and workspace\n"
        "  /new                          Start a fresh session\n"
        "  /mode <auto|execute|plan|investigate>  Show or set turn mode\n"
        "  /approve, /reject             Respond to a pending plan/tool approval\n"
        "  /always                       Approve and always allow the folders outside the project\n"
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
        import readline
    except ImportError:
        return
    readline.set_auto_history(False)


def _validate_mode(console: Console, mode: str) -> str:
    normalized = (mode or "").strip().lower()
    if normalized not in _VALID_MODES:
        console.print("[red]Invalid mode:[/red] ", end="")
        console.print(
            f"{mode!r}. Valid: {', '.join(_VALID_MODES)}",
            markup=False,
            highlight=False,
        )
        raise SystemExit(1)
    return normalized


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
        console.print(f"Session: {session_id or '(not started yet)'}", markup=False, highlight=False)
        console.print(f"Workspace: {os.path.abspath(working_dir)}", markup=False, highlight=False)
        console.print(f"Mode: {mode}", markup=False, highlight=False)
        return True, session_id, mode
    if cmd == "/new":
        console.print("[dim]Started a new session.[/dim]")
        return True, None, mode
    if cmd == "/mode":
        if not arg:
            console.print(
                f"Current mode: {mode} (valid: {', '.join(_VALID_MODES)})",
                markup=False,
                highlight=False,
            )
            return True, session_id, mode
        target = arg.lower()
        if target not in _VALID_MODES:
            console.print("[red]Invalid mode:[/red] ", end="")
            console.print(
                f"{arg!r}. Valid: {', '.join(_VALID_MODES)}",
                markup=False,
                highlight=False,
            )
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
    model: str | None = None,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    console = _make_console()
    abs_wd = os.path.abspath(working_dir)
    mode = _validate_mode(console, mode)

    pending_approval: dict | None = None

    def new_session() -> str | None:
        if model is None:
            return None
        console.print(f"Checking model: {model}", style="dim", markup=False)
        sid = start_model_session(base_url, abs_wd, model)
        console.print(f"Session: {sid}", style="dim", markup=False)
        return sid

    if session_id:
        pending_approval, session_err = fetch_session_approval(base_url, session_id, abs_wd)
        if session_err:
            console.print("[red]Error:[/red] ", end="")
            console.print(session_err, markup=False, highlight=False)
            raise SystemExit(1)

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
        try:
            result, had_error = stream_turn(
                console,
                base_url=base_url,
                user_text=user_text,
                session_id=session_id or new_session(),
                workspace_dir=abs_wd,
                mode=mode,
                approval=approval,
            )
        except httpx.ConnectError as exc:
            console.print("[red]Connection lost:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)
            raise SystemExit(1) from exc
        except httpx.HTTPError as exc:
            console.print("[red]HTTP error:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)
            raise SystemExit(1) from exc
        if result.get("cancelled"):
            raise SystemExit(130)
        out = str(result.get("text") or result.get("assistant_text") or "").strip()
        if (out or result.get("questions")) and not had_error:
            _print_reply(console, out, result)
        if had_error:
            raise SystemExit(1)
        return

    _enable_readline()
    console.print("[bold green]TARS[/bold green] ", end="")
    console.print(f"(connected to {base_url})", markup=False, highlight=False)
    console.print("[dim]Workspace:[/dim] ", end="")
    console.print(abs_wd, style="dim", markup=False, highlight=False)
    if session_id:
        console.print("[dim]Resuming session:[/dim] ", end="")
        console.print(session_id, style="dim", markup=False, highlight=False)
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

            if not session_id:
                session_id = new_session()
            result, had_error = stream_turn(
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
                if (
                    result.get("cancelled")
                    or result.get("admitted")
                    or result.get("done_error")
                ):
                    pending_approval = None
                continue

            out = str(result.get("text") or result.get("assistant_text") or "").strip()
            pending_approval = _print_reply(console, out, result)
        except EOFError:
            raise SystemExit(0)
        except httpx.ConnectError as exc:
            console.print("[red]Connection lost:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)
            console.print("[dim]Is 'tars serve' still running?[/dim]")
        except httpx.HTTPError as exc:
            console.print("[red]HTTP error:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            console.print("[red]ERROR:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)


def _run_standalone_mode(
    *,
    working_dir: str,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    from tars.agentic.integrations.local_browser import close_browser_session
    from tars.execution_approval import bind_approval_transition, capture_approval_transition
    from tars.hooks import load_plugins
    from tars.server.chat_state import (
        _append_assistant,
        _apply_user_message,
        _new_state,
        approve_pending_plan,
        clear_pending_plan,
        pending_plan_approval_error,
    )
    from tars.server.confirmation import (
        approval_command_message,
        parse_approval_decision,
        resolve_approval,
    )
    from tars.server.question_answers import (
        commit_question_resolution,
        resolve_pending_question_answers,
    )
    from tars.server.repository_context import pin_turn_repository
    from tars.server.stream_terminal import last_assistant_terminal_payload
    from tars.telemetry import get_tracer, setup_otel
    from tars.turn import concise_exception, run_turn

    console = _make_console()
    mode = _validate_mode(console, mode)

    setup_otel(
        os.environ.get("OTEL_SERVICE_NAME") or "tars",
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or None,
    )
    tracer = get_tracer()

    state = _new_state(working_dir=working_dir)
    state["session_id"] = secrets.token_urlsafe(18)
    pending_approval: dict | None = None

    load_plugins(working_dir)

    if one_shot_message is None:
        _enable_readline()
        console.print("[bold green]TARS[/bold green] (standalone mode)")
        console.print("[dim]Workspace:[/dim] ", end="")
        console.print(os.path.abspath(working_dir), style="dim", markup=False, highlight=False)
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
                            close_browser_session(str(state.get("session_id") or ""))
                            state = _new_state(working_dir=working_dir)
                            state["session_id"] = secrets.token_urlsafe(18)
                            pending_approval = None
                        continue

                pending_plan = state.get("_pending_plan")
                try:
                    approval = parse_approval_decision(_cli_approval(user_text, pending_approval))
                    approval_kind = resolve_approval(state, approval, "" if approval else user_text)
                    resolved_question_answers = resolve_pending_question_answers(
                        state, None, "" if approval else user_text,
                    )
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
                else:
                    requested_mode = normalize_chat_mode(mode, default=AUTO_CHAT_MODE)
                    state["_mode_picker"] = requested_mode
                    if resolved_question_answers and requested_mode == AUTO_CHAT_MODE:
                        prior_mode = str(state.get("_mode") or "execute")
                        state["_mode"] = (
                            prior_mode
                            if prior_mode in {"execute", "plan", "investigate", "video"}
                            else "execute"
                        )
                    else:
                        state["_mode"] = resolve_chat_mode(
                            user_text, state, requested_mode=requested_mode,
                        )
                if approval_kind is None and isinstance(pending_plan, dict):
                    clear_pending_plan(state)
                if resolved_question_answers:
                    commit_question_resolution(state, resolved_question_answers)
                pin_turn_repository(state)
                approval_transition = capture_approval_transition(
                    state, owner_id=state["user_id"], user_text=user_text,
                )
                _apply_user_message(
                    state, user_text, [], question_answers=resolved_question_answers,
                )
                state["_turn_token"] = str(uuid.uuid4())
                bind_approval_transition(state, approval_transition)
                if approval_kind == "plan" and not approve_pending_plan(state):
                    raise RuntimeError("The pending plan changed before it could be approved.")
                pending_approval = None
                decision = run_turn(state, user_text)

                if decision:
                    span.set_attribute("intent", decision.action)
                    if decision.action == "end":
                        raise SystemExit(0)

                out = (state.get("assistant_text") or "").strip()
                if out:
                    _append_assistant(state)
                    reply = last_assistant_terminal_payload(
                        state=state, session_id="", sessions=[], turn_id=state["_current_turn_id"],
                    ) or {}
                    display = reply["text"] if reply.get("approval") in {"plan", "tool"} else out
                    pending_approval = _print_reply(console, display, reply)
                    if one_shot_message is None and reply.get("approval") not in {"plan", "tool"}:
                        _print_recent_context(console, state.get("history") or [])
                if one_shot_message is not None:
                    if not out or reply.get("ok") is False:
                        raise SystemExit(1)
                    return
        except EOFError:
            raise SystemExit(0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            full_tb = traceback.format_exc()
            state["last_exception"] = concise_exception(full_tb)
            console.print("[red]ERROR:[/red] ", end="")
            console.print(str(exc), markup=False, highlight=False)
            if one_shot_message is not None:
                raise SystemExit(1) from exc


def run_text_session(
    *,
    working_dir: str,
    session_id: str | None = None,
    model: str | None = None,
    stream: bool = False,
    one_shot_message: str | None = None,
    mode: str = "auto",
) -> None:
    if model is not None:
        if session_id is not None:
            raise SystemExit("--model starts a new session and cannot be combined with --session.")
        model = model.strip()
        if not model:
            raise SystemExit("--model requires a nonempty model name.")
    base_url = server_url()
    if server_reachable(base_url):
        _run_client_mode(
            base_url=base_url,
            working_dir=working_dir,
            session_id=session_id,
            model=model,
            one_shot_message=one_shot_message,
            mode=mode,
        )
    else:
        console = _make_console()
        if model is not None or stream:
            raise SystemExit(f"--model and --stream require a running TARS backend at {base_url}. No turn was sent.")
        if session_id:
            console.print("[red]Error:[/red] ", end="")
            console.print(
                f"Cannot resume session {session_id!r} without a running server "
                f"at {base_url}. Start it with: tars serve",
                markup=False,
                highlight=False,
            )
            raise SystemExit(1)
        if one_shot_message is None:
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
