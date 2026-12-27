from __future__ import annotations

import pathlib
import typer

from supergraph.analyzers.events_adr import run_async_events_audit
from supergraph.analyzers.pipelines import run_declarative_pipeline
from supergraph.analyzers.what_if_weight import run_weight_budget, run_what_if
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present


def cmd_what_if(
    action: str = typer.Argument(..., help="Simulation: cut | drop"),
    arg1: str = typer.Argument(..., help="Source module (cut) or target module (drop)"),
    arg2: str = typer.Argument("", help="Destination module (required for cut)"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """In-memory Refactoring Simulator: test edge cuts or node drops without touching disk."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_what_if(sg, action, arg1, arg2)
    persist_and_present(sg.cfg.root, OutputSpec("what_if", f"{action}_{arg1}", None, clip, raw, summary), xml_text)


def cmd_weight(
    target: str = typer.Argument("", help="Optional screen/entrypoint target (omit for all)"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Bundle & Cold-Start Weight Budget: transitive modules, LOC & external packages per entrypoint."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_weight_budget(sg, target=target)
    persist_and_present(sg.cfg.root, OutputSpec("weight", target or "all", None, clip, raw, summary), xml_text)


def cmd_events(
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Async Event & Queue Linker: maps publish/emit/send_task <-> consumer/subscribe/on topics."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_async_events_audit(sg)
    persist_and_present(sg.cfg.root, OutputSpec("events", "async", None, clip, raw, summary), xml_text)


def cmd_pipe(
    name: str = typer.Argument("quick", help="Pipeline name from .supergraph.toml (built-in: quick, release)"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Run declarative Supergraph command pipelines (e.g. `sg pipe quick` or `sg pipe release`)."""
    xml_text, summary, ok = run_declarative_pipeline(root.resolve(), name)
    persist_and_present(root.resolve(), OutputSpec("pipe", name, None, False, False, summary), xml_text)
    if not ok:
        raise typer.Exit(code=1)


def register_v5_commands(app: typer.Typer) -> None:
    app.command("what-if", rich_help_panel="Architecture & Bricks")(cmd_what_if)
    app.command("weight", rich_help_panel="Architecture & Bricks")(cmd_weight)
    app.command("events", rich_help_panel="Flows, Atlas & Infra")(cmd_events)
    app.command("pipe", rich_help_panel="Git, Maintenance & CI")(cmd_pipe)
