from __future__ import annotations

import pathlib
import typer
from rich.console import Console

from supergraph.analyzers.brick_scaffolder import ScaffoldRequest, run_brick_scaffolder
from supergraph.analyzers.monolith_splitter import SplitRequest, run_monolith_split
from supergraph.analyzers.semantic_review import build_semantic_review_xml
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present, resolve_targets_with_fns

err_console = Console(stderr=True)


def cmd_review(
    base_ref: str = typer.Argument("auto", help="Git ref to diff AST against (auto, HEAD, HEAD~1, main)"),
    strict: bool = typer.Option(False, "--strict", help="Exit 1 if breaking API/DTO/symbol changes are detected"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Semantic Review XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Google-Critique AST Semantic PR Reviewer: Breaking symbols/DTOs/routes, CC spikes & UI/Test blast radius."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = build_semantic_review_xml(sg, base_ref=base_ref)
    persist_and_present(sg.cfg.root, OutputSpec("review", base_ref, None, clip, raw, summary), xml_text)
    if strict and 'risk="BREAKING_RISK"' in xml_text:
        raise typer.Exit(code=1)


def cmd_scaffold(
    kind: str = typer.Argument(..., help="Brick kind: feature | be-slice | fe-screen | fe-sdk | go-pkg | py-analyzer"),
    name: str = typer.Argument(..., help="Feature or brick name (e.g. checkout, OrderCard)"),
    domain: str = typer.Option("core", "--domain", "-d", help="Target DDD subdomain"),
    apply: bool = typer.Option(False, "--apply", help="Write generated brick files to disk (default: preview)"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Generative Brick & Vertical-Slice Scaffolder (DTO+Repo+UC+Router+SDK+Astryx/Screen+Tests+i18n)."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_brick_scaffolder(sg, ScaffoldRequest(kind=kind, name=name, domain=domain, apply=apply))
    persist_and_present(sg.cfg.root, OutputSpec("scaffold", f"{kind}_{name}", None, False, False, summary), xml_text)


def cmd_split(
    target: str = typer.Argument(..., help="Cracked monolith file (LCOM4 >= 2) to decompose"),
    cluster: int = typer.Option(2, "--cluster", "-k", help="1-based LCOM4 cluster index to extract (default: 2)"),
    apply: bool = typer.Option(False, "--apply", help="Extract submodule, add re-exports & run blast verify"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Automated LCOM4 AST Monolith Decomposer with import slicing, re-exports & protective rollback."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, [target])
    if not seeds:
        err_console.print(f"[red]No file matched:[/red] {target}")
        raise typer.Exit(code=1)
    xml_text, summary = run_monolith_split(sg, SplitRequest(rel_path=seeds[0], cluster_idx=cluster, apply=apply))
    persist_and_present(sg.cfg.root, OutputSpec("split", seeds[0], None, False, False, summary), xml_text)


def register_elite_commands(app: typer.Typer) -> None:
    app.command("review", rich_help_panel="Git, Maintenance & CI")(cmd_review)
    app.command("scaffold", rich_help_panel="Architecture & Bricks")(cmd_scaffold)
    app.command("split", rich_help_panel="Architecture & Bricks")(cmd_split)
