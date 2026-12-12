from __future__ import annotations

import os

import typer
from rich.console import Console
from rich.table import Table

from tars.project import ProjectManager
from tars.utils import json_dumps

console = Console()
project_app = typer.Typer(help="Project management commands")


@project_app.command("list")
def project_list(
    json: bool = typer.Option(False, "--json", help="Output JSON for machine parsing"),
):
    """List all registered projects."""
    pm = ProjectManager()
    projects = pm.list_projects()

    if json:
        payload = [
            {"name": name, "path": path}
            for name, path in sorted(projects, key=lambda x: x[0])
        ]
        typer.echo(json_dumps(payload))
        raise typer.Exit(code=0)

    if not projects:
        console.print("[dim]No projects registered. Use 'tars project add' to add one.[/dim]")
        return

    table = Table(title="Projects")
    table.add_column("Name", style="cyan")
    table.add_column("Path", style="dim")

    for name, path in projects:
        table.add_row(name, path)

    console.print(table)


@project_app.command("add")
def project_add(
    name: str = typer.Argument(..., help="Project name"),
    path: str = typer.Argument(None, help="Project path (defaults to current directory)"),
):
    """Register an existing project."""
    pm = ProjectManager()
    project_path = path or os.getcwd()
    pm.register_project(name, project_path)
    console.print(f"[green]Added project '{name}' at {project_path}[/green]")


@project_app.command("create")
def project_create(
    name: str = typer.Argument(..., help="Project name"),
    path: str = typer.Option(None, "--path", "-p", help="Custom path"),
):
    """Create a new project."""
    pm = ProjectManager()
    ctx = pm.create_project(name, path)
    console.print(f"[green]Created project '{name}' at {ctx.path}[/green]")


@project_app.command("info")
def project_info(
    name: str = typer.Argument(None, help="Project name (defaults to current directory)"),
):
    """Show project information."""
    pm = ProjectManager()

    if name:
        ctx = pm.switch_project(name)
    else:
        ctx = pm.switch_project(os.getcwd())

    console.print(f"[bold]{ctx.name}[/bold]")
    console.print(f"Path: {ctx.path}")

    if ctx.language:
        console.print(f"Language: {ctx.language}")
    if ctx.framework:
        console.print(f"Framework: {ctx.framework}")

    if ctx.key_files:
        console.print("\nKey files:")
        for f in ctx.key_files[:10]:
            console.print(f"  - {f}")

    if ctx.recent_changes:
        console.print("\nRecent changes:")
        for c in ctx.recent_changes[:5]:
            console.print(f"  - {c}")


@project_app.command("current")
def project_current(
    json: bool = typer.Option(False, "--json", help="Output JSON for machine parsing"),
):
    """
    Show the current project context (name/path), working directory, and active persona path.

    Output is deterministic and human-readable (no Rich styling required for this view).
    """
    from tars.soul import _soul_search_paths

    pm = ProjectManager()
    cwd = os.getcwd()

    # Resolve the current directory as a project; an unresolvable one is shown as unregistered.
    try:
        ctx = pm.switch_project(cwd)
    except ValueError:
        ctx = None

    if ctx:
        project_name = ctx.name
        project_path = ctx.path
        working_dir = ctx.path
    else:
        project_name = "(unregistered)"
        project_path = cwd
        working_dir = cwd

    persona_path = None
    for p in _soul_search_paths(working_dir):
        if p.exists():
            persona_path = str(p)
            break

    if json:
        typer.echo(
            json_dumps(
                {
                    "project": project_name,
                    "path": project_path,
                    "working_dir": working_dir,
                    "persona": persona_path or "(default)",
                }
            )
        )
        raise typer.Exit(code=0)

    typer.echo(f"Project: {project_name}")
    typer.echo(f"Path: {project_path}")
    typer.echo(f"Working dir: {working_dir}")
    typer.echo(f"Persona: {persona_path or '(default)'}")
