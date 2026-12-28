# ruff: noqa: E402
# Startup capture intentionally precedes workspace-aware imports.
import logging
import os
from pathlib import Path

import typer
from dotenv import dotenv_values, load_dotenv
from rich.console import Console

from tars.execution_policy import freeze_startup_policy

freeze_startup_policy()  # Must precede workspace-aware runtime imports.

from tars.agentic.integrations.chrome_pairing_config import freeze_pairing_configuration

freeze_pairing_configuration()  # Workspace dotenv must not opt in to native pairing.

from tars.cli_customization import skill_app, soul_app
from tars.cli_memory import memory_app
from tars.cli_projects import project_app
from tars.logging_context import LOG_DATE_FORMAT, LOG_FORMAT, install_logging_context
from tars.project import ProjectManager
from tars.text_mode import run_text_session
from tars.utils import json_dumps

logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    datefmt=LOG_DATE_FORMAT,
)


def _apply_console_log_level() -> None:
    # Handler level, not logger level: some libraries set their own logger levels.
    # Spawned provider workers re-import this module and inherit the variable.
    level = os.environ.get("TARS_LOG_LEVEL", "").strip().upper()
    if level:
        for handler in logging.getLogger().handlers:
            handler.setLevel(level)


_apply_console_log_level()
install_logging_context()

app = typer.Typer(
    name="tars",
    help="TARS - Agentic coding assistant",
    no_args_is_help=True,
)
console = Console()

app.add_typer(project_app, name="project")
app.add_typer(memory_app, name="memory")
app.add_typer(soul_app, name="soul")
app.add_typer(skill_app, name="skill")


@app.command()
def version():
    """Show TARS version."""
    from importlib.metadata import version as package_version

    console.print(f"TARS v{package_version('tars')}")











_PROVIDER_ENV_PREFIXES = ("TARS_", "OPENAI_", "AZURE_OPENAI_", "ANTHROPIC_", "QWEN_")


def _load_env_file(env_file: str, *, override: bool = False) -> None:
    if not os.path.exists(env_file):
        return
    file_values = dotenv_values(env_file)
    if override:
        for key, value in file_values.items():
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)
        return
    shadowed: list[str] = []
    for key, value in file_values.items():
        if not key.startswith(_PROVIDER_ENV_PREFIXES):
            continue
        file_val = (value or "").strip()
        if not file_val or key not in os.environ:
            continue
        shell_val = os.environ[key].strip()
        if shell_val != file_val:
            label = f"{key} (empty in shell)" if not shell_val else key
            shadowed.append(label)
    load_dotenv(env_file)
    if shadowed:
        console.print(
            "[yellow]Warning:[/yellow] ",
            end="",
        )
        console.print(
            f"{', '.join(shadowed)} in shell environment differs from "
            f"{os.path.basename(env_file)} (shell takes precedence; unset to use "
            f"{os.path.basename(env_file)}).",
            markup=False,
            highlight=False,
        )


def _resolve_project_working_dir(project: str | None) -> str:
    if not project:
        return os.getcwd()
    pm = ProjectManager()
    try:
        ctx = pm.switch_project(project)
    except ValueError as exc:
        console.print("[red]Error:[/red] ", end="")
        console.print(str(exc), markup=False, highlight=False)
        raise typer.Exit(code=1) from exc
    console.print("[dim]Project:[/dim] ", end="")
    console.print(ctx.name, style="dim", markup=False, highlight=False)
    return ctx.path


@app.command("text")
def text_mode(
    project: str = typer.Option(None, "--project", "-p", help="Project name or path"),
    session: str = typer.Option(None, "--session", "-s", help="Resume an existing session ID"),
    model: str | None = typer.Option(None, "--model", help="Probe and select a model for new server sessions"),
    stream: bool = typer.Option(False, "--stream", help="Require a streaming server; no standalone fallback"),
    message: str = typer.Option(
        None,
        "--message",
        "-m",
        help="Send a single message and exit (use '-' to read from stdin)",
    ),
    mode: str = typer.Option(
        "auto",
        "--mode",
        help="Turn mode: auto, execute, plan, or investigate",
    ),
):
    """Terminal client (connects to running server, or standalone fallback)."""
    _load_env_file(os.path.join(os.getcwd(), ".env"))
    # The conversation shares this terminal; keep runtime INFO logs out of it.
    os.environ.setdefault("TARS_LOG_LEVEL", "WARNING")
    _apply_console_log_level()

    working_dir = _resolve_project_working_dir(project)
    if message == "-":
        import sys

        message = sys.stdin.read()
    run_text_session(
        working_dir=working_dir,
        session_id=session,
        model=model,
        stream=stream,
        one_shot_message=message,
        mode=mode,
    )


def _serve_impl(
    *,
    project: str | None,
    host: str,
    port: int,
    reload: bool,
    prefer_env_file: bool,
    stop_with_parent: bool,
) -> None:
    _load_env_file(os.path.join(os.getcwd(), ".env"), override=prefer_env_file)

    working_dir = _resolve_project_working_dir(project)

    from tars.agentic.integrations.app_mcp import adopt_app_connection
    from tars.server.server import run

    adopt_app_connection()

    run(host=host, port=port, working_dir=working_dir, reload=reload, stop_with_parent=stop_with_parent)


@app.command("serve")
def serve_mode(
    project: str = typer.Option(None, "--project", "-p", help="Project name or path"),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8787, "--port", "-P", help="Bind port"),
    reload: bool = typer.Option(False, "--reload", help="Auto-restart server on code changes"),
    prefer_env_file: bool = typer.Option(
        False, "--prefer-env-file", help="Let .env win over variables already set in the shell",
    ),
    stop_with_parent: bool = typer.Option(
        False, "--stop-with-parent", hidden=True, help="Stop when stdin closes. The desktop app runs this",
    ),
):
    """Start the TARS backend (API for the desktop app and terminal client, plus enabled channels)."""
    _serve_impl(
        project=project, host=host, port=port, reload=reload, prefer_env_file=prefer_env_file,
        stop_with_parent=stop_with_parent,
    )


@app.command("configure", hidden=True)
def configure(
    list_provider: str = typer.Option(None, "--list-models", help="List this provider's models instead of saving"),
):
    """Test model settings read from stdin as JSON, and save them to .env here. The desktop app runs this."""
    import json as _json
    import sys

    from tars.model_setup import apply_settings, list_models, test_and_save

    values = _json.load(sys.stdin)
    try:
        apply_settings(values)
        if list_provider:
            reply = {"ok": True, "models": list_models(list_provider)}
        else:
            test_and_save(os.getcwd(), values)
            reply = {"ok": True}
    except Exception as exc:  # The app shows any reason to the user.
        logging.getLogger("tars").warning("model setup failed: %s", type(exc).__name__)
        reply = {"ok": False, "error": str(exc), "status": getattr(exc, "status_code", None)}
    typer.echo(json_dumps(reply))


@app.command("status")
def server_status(
    json: bool = typer.Option(False, "--json", help="Output JSON for machine parsing"),
):
    """Check if the TARS server is running."""
    import json as _json
    import urllib.error
    import urllib.request

    def _fetch_json(url: str, *, timeout_sec: int) -> dict:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return _json.loads(resp.read())

    base_url = os.environ.get("TARS_SERVER_URL") or "http://127.0.0.1:8787"
    url = f"{base_url}/api/health"

    if json:
        try:
            data = _fetch_json(url, timeout_sec=3)
        except urllib.error.HTTPError as e:
            typer.echo(
                json_dumps(
                    {
                        "ok": False,
                        "url": url,
                        "error": f"http {e.code} {e.reason}",
                        "working_dir": None,
                        "channels": [],
                    }
                )
            )
            raise typer.Exit(code=1) from e
        except (urllib.error.URLError, TimeoutError) as e:
            typer.echo(
                json_dumps(
                    {
                        "ok": False,
                        "url": url,
                        "error": "unreachable",
                        "working_dir": None,
                        "channels": [],
                    }
                )
            )
            raise typer.Exit(code=1) from e

        typer.echo(
            json_dumps(
                {
                    "ok": True,
                    "url": url,
                    "error": None,
                    "working_dir": data.get("working_dir"),
                    "channels": data.get("channels") or [],
                }
            )
        )
        raise typer.Exit(code=0)

    try:
        data = _fetch_json(url, timeout_sec=3)
    except urllib.error.HTTPError as e:
        console.print(
            f"[red]TARS status failed[/red]: {e.code} {e.reason}. "
            f"Is the server running at {url}?"
        )
        raise typer.Exit(code=1) from e
    except (urllib.error.URLError, TimeoutError) as e:
        console.print(
            f"[red]TARS status failed[/red]: could not reach server at {url}. "
            "Start it with: tars serve"
        )
        raise typer.Exit(code=1) from e

    console.print(f"[bold green]TARS is running[/bold green] at {base_url}")
    console.print(f"  Working dir: {data.get('working_dir', '?')}")
    channels = data.get("channels") or []
    if channels:
        console.print(f"  Channels: {', '.join(channels)}")
    else:
        console.print("  Channels: none")


@app.command("metrics")
def show_metrics(
    json: bool = typer.Option(False, "--json", help="Output JSON for machine parsing"),
):
    """Show TARS reliability metrics."""
    import json as _json
    import urllib.error
    import urllib.request

    base_url = os.environ.get("TARS_SERVER_URL") or "http://127.0.0.1:8787"
    url = f"{base_url}/api/metrics"

    data = None
    source = None

    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read())
            source = "server"
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
        # Keep failures actionable and visible; allow disk fallback for metrics.
        # Do not emit noisy stack traces for expected connectivity issues.
        _err = str(e) or e.__class__.__name__
        wd = os.environ.get("TARS_WORKING_DIR") or os.getcwd()
        p = Path(wd) / ".tars" / "metrics.json"
        if p.exists():
            data = _json.loads(p.read_text(encoding="utf-8"))
            source = "disk"
        else:
            if json:
                typer.echo(
                    json_dumps(
                        {
                            "ok": False,
                            "url": url,
                            "error": _err,
                            "source": None,
                            "data": None,
                        }
                    )
                )
                raise typer.Exit(code=1) from e
            raise

    if not data:
        if json:
            typer.echo(
                json_dumps(
                    {
                        "ok": False,
                        "url": url,
                        "error": "no metrics available",
                        "source": source,
                        "data": None,
                    }
                )
            )
            raise typer.Exit(code=1)
        console.print("[red]No metrics available.[/red] Start the server or run some turns first.")
        return

    if json:
        typer.echo(
            json_dumps(
                {
                    "ok": True,
                    "url": url,
                    "error": None,
                    "source": source,
                    "data": data,
                }
            )
        )
        raise typer.Exit(code=0)

    if source == "disk":
        console.print("[dim](loaded from disk — server not running)[/dim]\n")

    console.print("[bold]TARS Metrics[/bold]\n")

    t = data.get("turn", {})
    console.print("[bold cyan]Turn[/bold cyan]")
    console.print(f"  Total: {t.get('total', 0)}")
    console.print(f"  Success rate: {t.get('success_rate', 0)}%")
    console.print(f"  Empty output rate: {t.get('empty_output_rate', 0)}%")

    mem = data.get("memory", {})
    console.print("\n[bold cyan]Memory[/bold cyan]")
    console.print(f"  Hit rate: {mem.get('hit_rate', 0)}%")
    console.print(f"  Hits: {mem.get('hits', 0)}  Misses: {mem.get('misses', 0)}")
    console.print(
        f"  Consolidations: {mem.get('consolidations', 0)}  Facts produced: {mem.get('facts_produced_total', 0)}"
    )

    console.print(f"\n[dim]Uptime: {data.get('uptime_seconds', 0)}s[/dim]")


if __name__ == "__main__":
    app()
