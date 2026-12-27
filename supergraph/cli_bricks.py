from __future__ import annotations

import pathlib
import typer
from rich.console import Console

from supergraph.analyzers.brick_radar import run_brick_radar
from supergraph.analyzers.brick_spec import build_brick_spec_xml
from supergraph.analyzers.graph_mri import run_graph_mri
from supergraph.analyzers.ledger_hub import build_cross_stack_ledger
from supergraph.analyzers.package_adoption import run_package_adoption
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present, resolve_targets_with_fns

err_console = Console(stderr=True)


def cmd_bricks(
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Brick Radar XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Architectural Brick Radar: Inventory (Have), Missing Layer/DTO/Test Bricks & Cracked/Hollow Bricks."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_brick_radar(sg)
    nxt = "supergraph split <file> --apply" if "CRACKED_MONOLITH_BRICK" in xml_text else None
    persist_and_present(sg.cfg.root, OutputSpec("bricks", "radar", None, clip, raw, summary, next_step=nxt), xml_text)


def cmd_adoption(
    package: str = typer.Argument("auto", help="Package name (e.g. @astryxdesign/core, rich, typer) or 'auto'"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Adoption XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Package & Design-System Intelligence: Capability Utilization, .d.ts Props & Shadow-Brick Reinventions."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_package_adoption(sg, None if package == "auto" else package)
    persist_and_present(sg.cfg.root, OutputSpec("adoption", package, None, clip, raw, summary), xml_text)


def cmd_ledger(
    query: str = typer.Argument("", help="Optional filter (symbol, table, ENV, endpoint, i18n key)"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Cross-Stack Ledger XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Unified Cross-Stack Entity Ledger: ENV <-> DB <-> Routes/DTOs <-> SDK <-> Screens <-> i18n."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = build_cross_stack_ledger(sg, query=query)
    persist_and_present(sg.cfg.root, OutputSpec("ledger", query or "all", None, clip, raw, summary), xml_text)


def cmd_spec(
    target: str = typer.Argument(..., help="Target brick file or symbol to generate AI Technical Passport for"),
    goal: str = typer.Option("", "--goal", "-g", help="Optional refactoring or feature objective"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Brick Spec XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """12-25 KB AI Brick Technical Passport: Diagnosis + Golden Exemplar + .d.ts/DTO Contracts + Apply Template."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, [target])
    if not seeds:
        err_console.print(f"[red]No brick matched:[/red] {target}")
        raise typer.Exit(code=1)
    xml_text, summary = build_brick_spec_xml(sg, seeds[0], goal=goal)
    persist_and_present(sg.cfg.root, OutputSpec("spec", seeds[0], None, clip, raw, summary), xml_text)




def cmd_mri(
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Architecture MRI XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Architecture MRI: Dominator SPOFs, Betweenness Bridges, Louvain Alignment & Martin Main Sequence."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_graph_mri(sg)
    persist_and_present(sg.cfg.root, OutputSpec("mri", "arch", None, clip, raw, summary), xml_text)


def register_brick_commands(app: typer.Typer) -> None:
    for name, fn in (("bricks", cmd_bricks), ("adoption", cmd_adoption), ("ledger", cmd_ledger), ("spec", cmd_spec), ("mri", cmd_mri)):
        app.command(name, rich_help_panel="Architecture & Bricks")(fn)
