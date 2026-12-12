from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console

console = Console()
skill_app = typer.Typer(help="SKILL.md management commands")
soul_app = typer.Typer(help="Persona / SOUL.md commands")


@skill_app.command("list")
def skill_list():
    """List all discovered skills."""
    from tars.skills.loader import load_skills

    skills = load_skills(os.getcwd())
    if not skills:
        console.print(
            "[dim]No skills found. Place .md files in .tars/skills/ or ~/.tars/skills/[/dim]"
        )
        return
    from rich.table import Table

    table = Table(title="Skills")
    table.add_column("Name", style="cyan")
    table.add_column("Trigger", style="yellow")
    table.add_column("Path", style="dim")
    for s in skills:
        table.add_row(s.name, s.trigger, str(s.path))
    console.print(table)


@skill_app.command("show")
def skill_show(name: str = typer.Argument(..., help="Skill name")):
    """Show skill content."""
    from tars.skills.loader import load_skills

    skills = load_skills(os.getcwd())
    for s in skills:
        if s.name == name:
            console.print(f"[bold cyan]{s.name}[/bold cyan] (trigger: {s.trigger})")
            console.print(s.content)
            return
    raise typer.BadParameter(f"Skill not found: {name}")


@skill_app.command("init")
def skill_init(
    name: str = typer.Argument(..., help="Skill name"),
    scope: str = typer.Argument("project", help="project or global"),
):
    """Create a starter SKILL.md file."""
    if scope == "global":
        target = Path(os.path.expanduser("~")) / ".tars" / "skills" / f"{name}.md"
    elif scope == "project":
        target = Path(os.getcwd()) / ".tars" / "skills" / f"{name}.md"
    else:
        raise typer.BadParameter("scope must be 'project' or 'global'")

    if target.exists():
        console.print(f"[yellow]Already exists:[/yellow] {target}")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "---\n"
        f"name: {name}\n"
        f"trigger: {name}\n"
        "---\n\n"
        f"# {name}\n\n"
        "Instructions for this skill go here.\n"
    )
    target.write_text(content, encoding="utf-8")
    console.print(f"[green]Created:[/green] {target}")


@soul_app.command("show")
def soul_show():
    """Show the active SOUL.md persona."""
    from tars.soul import load_soul

    content = load_soul(working_dir=os.getcwd())
    console.print("[bold cyan]Active persona:[/bold cyan]")
    console.print(content)


@soul_app.command("path")
def soul_path():
    """Show where SOUL.md is loaded from (or would be)."""
    from tars.soul import _soul_search_paths

    for p in _soul_search_paths(os.getcwd()):
        exists = p.exists()
        tag = "[green]ACTIVE[/green]" if exists else "[dim]not found[/dim]"
        console.print(f"  {p} {tag}")
        if exists:
            return
    console.print("[dim]Using built-in default persona.[/dim]")


@soul_app.command("init")
def soul_init(
    scope: str = typer.Argument("project", help="project or global"),
):
    """Create a starter SOUL.md in project (.tars/) or global (~/.tars/)."""
    from tars.soul import _DEFAULT_SOUL

    if scope == "global":
        target = Path(os.path.expanduser("~")) / ".tars" / "SOUL.md"
    elif scope == "project":
        target = Path(os.getcwd()) / ".tars" / "SOUL.md"
    else:
        raise typer.BadParameter("scope must be 'project' or 'global'")

    if target.exists():
        console.print(f"[yellow]Already exists:[/yellow] {target}")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_DEFAULT_SOUL, encoding="utf-8")
    console.print(f"[green]Created:[/green] {target}")
    console.print("[dim]Edit it to customize TARS's persona.[/dim]")
