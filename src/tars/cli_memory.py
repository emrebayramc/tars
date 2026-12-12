from __future__ import annotations

import os

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

console = Console()
memory_app = typer.Typer(help="Memory commands")


@memory_app.command("list")
def memory_list(
    limit: int = typer.Option(30, "--limit", "-n", help="Max facts to show"),
):
    """List stored facts."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    facts = store.list_all(limit=limit)
    store.close()
    if not facts:
        console.print("[dim]No facts stored.[/dim]")
        return
    table = Table(title="Memory Facts")
    table.add_column("ID", style="dim")
    table.add_column("Key", style="cyan")
    table.add_column("Value")
    table.add_column("Pin", style="yellow")
    for f in facts:
        table.add_row(str(f.id), f.key, f.value[:80], "Y" if f.pinned else "")
    console.print(table)


@memory_app.command("search")
def memory_search(
    query: str = typer.Argument(..., help="Search query"),
    limit: int = typer.Option(20, "--limit", "-n"),
):
    """Search facts by keyword."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    facts = store.search(query, limit=limit)
    store.close()
    if not facts:
        console.print("[dim]No matching facts.[/dim]")
        return
    for f in facts:
        pin = " [yellow][pinned][/yellow]" if f.pinned else ""
        console.print(f"[cyan]#{f.id}[/cyan] {f.key}: {f.value}{pin}")


@memory_app.command("show")
def memory_show(fact_id: int = typer.Argument(..., help="Fact ID")):
    """Show a specific fact."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    f = store.get(fact_id)
    store.close()
    console.print(f"[cyan]#{f.id}[/cyan] {f.key}")
    console.print(f"Value: {f.value}")
    console.print(f"Source: {f.source}")
    console.print(f"Created: {f.created_at}")
    console.print(f"Updated: {f.updated_at}")
    console.print(f"Pinned: {f.pinned}")


@memory_app.command("pin")
def memory_pin(fact_id: int = typer.Argument(..., help="Fact ID")):
    """Pin a fact (always included in context)."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    store.pin(fact_id)
    store.close()
    console.print(f"[green]Pinned fact #{fact_id}[/green]")


@memory_app.command("unpin")
def memory_unpin(fact_id: int = typer.Argument(..., help="Fact ID")):
    """Unpin a fact."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    store.unpin(fact_id)
    store.close()
    console.print(f"Unpinned fact #{fact_id}")


@memory_app.command("delete")
def memory_delete(fact_id: int = typer.Argument(..., help="Fact ID")):
    """Delete a fact."""
    from tars.memory.store import open_fact_store

    store = open_fact_store(os.getcwd())
    store.delete(fact_id)
    store.close()
    console.print(f"[red]Deleted fact #{fact_id}[/red]")


@memory_app.command("consolidate")
def memory_consolidate_cmd():
    """Run consolidation: extract facts from recent events."""
    env_file = os.path.join(os.getcwd(), ".env")
    if os.path.exists(env_file):
        load_dotenv(env_file)

    from tars.memory.consolidate import consolidate
    from tars.memory.store import open_event_store, open_fact_store

    es = open_event_store(os.getcwd())
    fs = open_fact_store(os.getcwd())
    n = consolidate(es, fs)
    fs.close()
    console.print(f"[green]Consolidated {n} facts[/green]")


@memory_app.command("recall")
def memory_recall(
    query: str = typer.Argument(..., help="Semantic search query"),
    limit: int = typer.Option(10, "--limit", "-n"),
):
    """Semantic recall from vector memory."""
    from tars.memory.vector import open_vector_memory

    vm = open_vector_memory(os.getcwd())
    results = vm.recall(query, limit=limit)
    if not results:
        console.print("[dim]No vector memories found.[/dim]")
        return
    for r in results:
        score = f"{r['score']:.4f}" if r.get("score") else "?"
        console.print(f"[cyan][{r['key']}][/cyan] (dist={score}) {r['text'][:120]}")


@memory_app.command("store")
def memory_store_cmd(
    key: str = typer.Argument(..., help="Memory key"),
    text: str = typer.Argument(..., help="Memory text"),
):
    """Manually store a vector memory."""
    from tars.memory.vector import open_vector_memory

    vm = open_vector_memory(os.getcwd())
    vm.store(key, text, source="manual")
    console.print(f"[green]Stored:[/green] {key}")


@memory_app.command("forget")
def memory_forget(
    key: str = typer.Argument(..., help="Memory key to forget"),
):
    """Remove all vector memories with a given key."""
    from tars.memory.vector import open_vector_memory

    vm = open_vector_memory(os.getcwd())
    n = vm.forget(key)
    console.print(f"[red]Forgot {n} memories with key={key}[/red]")
