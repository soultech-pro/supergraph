from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import typer
from rich.console import Console

from supergraph.analyzers.codemod import CODEMOD_RECIPES, run_named_recipe
from supergraph.analyzers.tool_orchestrator import emit_d2_diagram, install_missing_tools, run_doctor_check, try_render_d2_svg
from supergraph.analyzers.flow_tracer import build_atlas_artifacts, build_flow_artifacts, render_flow_tree_tty
from supergraph.analyzers.v3_ops import build_handoff_xml, build_preflight_xml, run_arch_drift, run_autofix
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import (
    OutputSpec,
    ensure_project_workspace,
    git_dirty_nodes,
    make_slug,
    persist_and_present,
    resolve_targets_with_fns,
)

err_console = Console(stderr=True)


def _try_render_mermaid_term(mmd_path: pathlib.Path) -> None:
    m_bin = shutil.which("mermaid-term") or str(pathlib.Path.home() / "go/bin/mermaid-term")
    if pathlib.Path(m_bin).is_file():
        subprocess.run([m_bin, str(mmd_path)], check=False)


def cmd_flow(
    targets: list[str] = typer.Argument(..., help="Screen, Router, Function, or DB Table to trace end-to-end"),
    hops: int = typer.Option(3, "--hops", help="Forward hops across stack"),
    mermaid_only: bool = typer.Option(False, "--mmd", help="Copy/output Mermaid sequenceDiagram instead of XML"),
    d2: bool = typer.Option(False, "--d2", help="Also emit declarative D2 diagram (.d2 / .svg)"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy output to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw output to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """End-to-End Client & Process Journey: saves .supergraph/flow_*.xml + companion .mmd sequenceDiagram."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, surgical = resolve_targets_with_fns(sg, targets)
    if not seeds:
        err_console.print(f"[red]No targets matched:[/red] {targets}")
        raise typer.Exit(code=1)
    label = "_".join(targets)
    fb = build_flow_artifacts(sg, seeds, label, hops=hops, raw_targets=targets, surgical=surgical)
    diag_dir = ensure_project_workspace(sg.cfg.root) / "diagrams"
    diag_dir.mkdir(parents=True, exist_ok=True)
    mmd_path = diag_dir / f"flow_{make_slug(label)}.mmd"
    mmd_path.write_text(fb.mermaid_text, encoding="utf-8")
    if sys.stdout.isatty() and not raw:
        render_flow_tree_tty(label, fb.depths, fb.edge_calls, fb.contracts)
        _try_render_mermaid_term(mmd_path)
    summary = [*fb.summary, f"Mermaid Sequence: [bold cyan].supergraph/diagrams/{mmd_path.name}[/bold cyan]"]
    if d2:
        d2_edges = [(u, v, ", ".join(syms[:2])) for (u, v), syms in fb.edge_calls.items()]
        d2_p = diag_dir / f"flow_{make_slug(label)}.d2"
        d2_p.write_text(emit_d2_diagram(f"Flow: {label}", d2_edges), encoding="utf-8")
        svg_p = try_render_d2_svg(d2_p)
        summary.append(f"D2 Diagram: [bold cyan].supergraph/diagrams/{d2_p.name}[/bold cyan]" + (f" (+{svg_p.name})" if svg_p else ""))
    payload, ext = (fb.mermaid_text, "mmd") if mermaid_only else (fb.xml_text, "xml")
    persist_and_present(sg.cfg.root, OutputSpec("flow", label, None, clip, raw, summary, ext), payload)


def cmd_atlas(
    d2: bool = typer.Option(False, "--d2", help="Also emit declarative D2 overview (.d2 / .svg)"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Atlas XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Whole-App Process Atlas: maps all entrypoints -> services -> REST endpoints -> DB tables + orphans."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, mmd_text, summary = build_atlas_artifacts(sg)
    diag_dir = ensure_project_workspace(sg.cfg.root) / "diagrams"
    diag_dir.mkdir(parents=True, exist_ok=True)
    (diag_dir / "atlas_repo.mmd").write_text(mmd_text, encoding="utf-8")
    summary.append("Mermaid Overview: [bold cyan].supergraph/diagrams/atlas_repo.mmd[/bold cyan]")
    if d2:
        d2_edges = [(u, v, "") for u, v in sorted(sg.digraph.edges())[:40]]
        d2_p = diag_dir / "atlas_repo.d2"
        d2_p.write_text(emit_d2_diagram("Repo Atlas", d2_edges), encoding="utf-8")
        svg_p = try_render_d2_svg(d2_p)
        summary.append("D2 Overview: [bold cyan].supergraph/diagrams/atlas_repo.d2[/bold cyan]" + (f" (+{svg_p.name})" if svg_p else ""))
    persist_and_present(sg.cfg.root, OutputSpec("atlas", "repo", None, clip, raw, summary), xml_text)


def cmd_handoff(
    note: str = typer.Option("", "--note", "-n", help="Short status or next goal for the new AI chat"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Handoff XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Compact 4-10 KB AI Chat Relay Packet (git delta + modified symbols + invariants + regressions)."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = build_handoff_xml(sg, note=note)
    persist_and_present(sg.cfg.root, OutputSpec("handoff", "session", None, clip, raw, summary), xml_text)


def cmd_drift(
    save: bool = typer.Option(False, "--save", "-s", help="Save topology snapshot into .supergraph-baseline.json"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Drift XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Architectural Drift & Atomic Design Purity checker against .supergraph-baseline.json."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_arch_drift(sg, save_snapshot=save)
    persist_and_present(sg.cfg.root, OutputSpec("drift", "arch", None, clip, raw, summary), xml_text)


def cmd_autofix(
    targets: list[str] = typer.Argument(None, help="Optional targets; omit for git-modified files"),
    all_files: bool = typer.Option(False, "--all", help="Run deterministic fixes across entire repository"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview deterministic fixes without writing"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Deterministic Fixer (ruff check+format, gofmt/golangci-lint, FK index=True, #hex tokens, dead exports) + rollback."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    scope = sorted(sg.digraph.nodes()) if all_files else (resolve_targets_with_fns(sg, targets)[0] if targets else git_dirty_nodes(sg))
    if not scope:
        Console().print("[green]No dirty or target files to autofix (pass --all for full repo).[/green]")
        return
    xml_text, summary = run_autofix(sg, scope, dry_run=dry_run)
    persist_and_present(sg.cfg.root, OutputSpec("autofix", "preview" if dry_run else "applied", None, False, False, summary), xml_text)


def cmd_recipe(
    name: str = typer.Argument("list", help="Recipe name (or 'list' to view built-in polyglot AST recipes)"),
    subpath: str = typer.Option(".", "--path", help="Subdirectory or file"),
    apply: bool = typer.Option(False, "--apply", help="Apply AST recipe rewrite in-place"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Run built-in senior idiomatic AST recipes (TS/React, Python, Go) via Rust ast-grep."""
    if name == "list":
        for k, (lang, pat, _, desc) in sorted(CODEMOD_RECIPES.items()):
            Console().print(f"• [bold cyan]{k}[/bold cyan] [dim]({lang})[/dim] — {desc}  [yellow]`{pat}`[/yellow]")
        return
    persist_and_present(root.resolve(), OutputSpec("recipe", name), run_named_recipe(root.resolve(), name, subpath=subpath, apply=apply))


def cmd_preflight(
    strict: bool = typer.Option(False, "--strict", help="Exit 1 if Flight Readiness is NO-GO"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Preflight XML to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """SpaceX / Google Flight-Readiness Review: Verify + Drift + SQL Audit + Blast Risk + Stacked Edit Order."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary, go_ok = build_preflight_xml(sg)
    persist_and_present(sg.cfg.root, OutputSpec("preflight", "gate", None, clip, False, summary), xml_text)
    if strict and not go_ok:
        raise typer.Exit(code=1)




def cmd_doctor(
    install: bool = typer.Option(False, "--install", help="Auto-install missing Go/Rust/Node binaries"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Doctor XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Check or auto-install Go/Rust ecosystem binaries (oxlint, difft, gitleaks, osv-scanner, d2, scc, deadcode)."""
    xml_text, summary = install_missing_tools() if install else run_doctor_check()
    persist_and_present(root.resolve(), OutputSpec("doctor", "install" if install else "toolchain", None, clip, raw, summary), xml_text)


def register_v3_commands(app: typer.Typer) -> None:
    app.command("flow", rich_help_panel="Flows, Atlas & Infra")(cmd_flow)
    app.command("atlas", rich_help_panel="Flows, Atlas & Infra")(cmd_atlas)
    app.command("handoff", rich_help_panel="AI Context & Patching")(cmd_handoff)
    app.command("drift", rich_help_panel="Security, Contracts & UX")(cmd_drift)
    app.command("autofix", rich_help_panel="Git, Maintenance & CI")(cmd_autofix)
    app.command("recipe", rich_help_panel="Git, Maintenance & CI")(cmd_recipe)
    app.command("preflight", rich_help_panel="Git, Maintenance & CI")(cmd_preflight)
    app.command("doctor", rich_help_panel="Git, Maintenance & CI")(cmd_doctor)
