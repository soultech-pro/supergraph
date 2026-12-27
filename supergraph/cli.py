from __future__ import annotations

import pathlib
import sys
from xml.sax.saxutils import escape
import typer
from rich.console import Console

from supergraph.analyzers.ai_scaffolding import PROFILES
from supergraph.analyzers.mission_pack import MissionPackOpts, build_mission_pack_xml, run_blast_verification, select_task_ppr_seeds
from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.cli_ops import register_ops_commands
from supergraph.cli_bricks import register_brick_commands
from supergraph.cli_elite import register_elite_commands
from supergraph.cli_infra import register_infra_commands
from supergraph.cli_lego import register_lego_commands
from supergraph.analyzers.brief_compiler import symbolic_blast_radius
from supergraph.cli_v5 import register_v5_commands
from supergraph.cli_v55 import register_v55_commands
from supergraph.cli_domains import register_domain_commands
from supergraph.cli_v3 import register_v3_commands
from supergraph.config import SupergraphConfig
from supergraph.emitters.rich_ui import render_pretty_inspect, render_pretty_repo_map
from supergraph.emitters.xml_emitter import (
    SliceOptions,
    emit_refactor_plan_xml,
    emit_repo_map_xml,
    emit_slice_xml,
    emit_symbol_xml,
)
from supergraph.graph.builder import build_repo_supergraph
from supergraph.parsers.scip_bridge import query_scip_symbol
from supergraph.workspace import (
    OutputSpec,
    configure_runtime_ui,
    git_dirty_nodes,
    persist_and_present,
    resolve_targets_with_fns,
)

app = typer.Typer(
    name="supergraph",
    help="Supergraph v5.0 — Polyglot AST Cockpit, Brick Engine & AI Synthesis Platform.",
    add_completion=False,
)
err_console = Console(stderr=True)


@app.callback()
def _main_callback(
    compact: bool = typer.Option(False, "--compact", help="Single-line compact terminal output without Rich panels"),
    json_out: bool = typer.Option(False, "--json", help="Emit machine-readable JSON artifact receipt to stdout"),
) -> None:
    configure_runtime_ui(compact=compact, json_out=json_out)


def _resolve_pack_seeds(sg, targets: list[str] | None, dirty: bool, task: str | None) -> tuple[list[str], dict[str, str], str]:
    if task:
        return select_task_ppr_seeds(sg, task), {}, f"task_{task[:24]}"
    if dirty:
        return git_dirty_nodes(sg), {}, "git_dirty"
    seeds, surgical = resolve_targets_with_fns(sg, targets or [])
    return seeds, surgical, "_".join(targets or seeds)


@app.command("pack", rich_help_panel="AI Context & Patching")
def cmd_pack(
    targets: list[str] = typer.Argument(None, help="Feature/screen/files (e.g. TMA04 TMA10) or omit with --dirty"),
    dirty: bool = typer.Option(False, "--dirty", "-d", help="Pack all git-modified files"),
    task: str | None = typer.Option(None, "--task", "-t", help="Natural-language task (BM25 + Personalized PageRank)"),
    hops: int = typer.Option(2, "--hops", help="Forward dependency hops"),
    budget_kb: int = typer.Option(65, "--budget-kb", "-b", help="Target XML size budget in KB"),
    mode: str = typer.Option("smart", "--mode", "-m", help="Packing mode: smart | depth | minimal"),
    profile: str | None = typer.Option(None, "--profile", "-p", help="Model size preset: tiny | std | deep"),
    step: int | None = typer.Option(None, "--step", "-s", help="Micro-task cluster #N for step-by-step refactoring"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy complete Mission Packet XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout even in TTY"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """1-Command AI Mission Packet: Linters + Props/Class Blueprint + 2-Tier Context in .supergraph/pack_*.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, surgical, label = _resolve_pack_seeds(sg, targets, dirty, task)
    if not seeds:
        err_console.print("[red]No targets matched (pass target names, --dirty, or --task)[/red]")
        raise typer.Exit(code=1)
    if profile in PROFILES:
        budget_kb, hops = PROFILES[profile]
    if step is not None and len(seeds) == 1:
        clusters = compute_split_clusters(sg, seeds[0])
        if 1 <= step <= len(clusters):
            surgical[seeds[0]] = ",".join(s.split(".")[-1] for s in clusters[step - 1])
            budget_kb, hops = min(budget_kb, 28), 1
            label = f"{label}_step{step}" 
    xml_text, summary = build_mission_pack_xml(sg, label, seeds, surgical, MissionPackOpts(hops=hops, budget_kb=budget_kb, mode=mode))
    persist_and_present(sg.cfg.root, OutputSpec("pack", label, out, clip, raw, summary), xml_text)


@app.command("verify", rich_help_panel="Git, Maintenance & CI")
def cmd_verify(
    targets: list[str] = typer.Argument(None, help="Optional targets; omit to verify current git-modified files"),
    ratchet: bool = typer.Option(True, "--ratchet/--all-findings", help="Filter against .supergraph-baseline.json"),
    strict: bool = typer.Option(False, "--strict", help="Exit code 1 if any linter or impacted test fails"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy verification XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Closed-loop Verifier: runs AST audit + Ruff + tsc + ONLY impacted pytest/vitest suites."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds = resolve_targets_with_fns(sg, targets)[0] if targets else git_dirty_nodes(sg)
    if not seeds:
        err_console.print("[yellow]No modified or target files found to verify.[/yellow]")
        return
    label = "_".join(targets) if targets else f"dirty_{len(seeds)}f"
    xml_text, summary, ok = run_blast_verification(sg, seeds, label, ratchet=ratchet)
    persist_and_present(sg.cfg.root, OutputSpec("verify", label, out, clip, raw, summary), xml_text)
    if strict and not ok:
        raise typer.Exit(code=1)


@app.command("inspect", rich_help_panel="Architecture & Bricks")
@app.command("props", rich_help_panel="Architecture & Bricks")
def cmd_inspect(
    targets: list[str] = typer.Argument(..., help="Component, hook, Python/Go module, or screen ID"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Also copy Refactor Plan XML to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Rich Terminal Dashboard + auto-saves .supergraph/plan_<target>.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, targets)
    if not seeds:
        err_console.print(f"[red]No files matched:[/red] {targets}")
        raise typer.Exit(code=1)
    render_pretty_inspect(sg, targets, seeds)
    persist_and_present(sg.cfg.root, OutputSpec("plan", "_".join(targets), None, clip, False, ["Saved companion Refactor Blueprint XML."]), emit_refactor_plan_xml(sg, targets, seeds))


@app.command("ctx", rich_help_panel="AI Context & Patching")
@app.command("slice", rich_help_panel="AI Context & Patching")
def cmd_slice(
    targets: list[str] = typer.Argument(None, help="Target(s): TMA04, file.py:func, symbol (or omit with --dirty)"),
    dirty: bool = typer.Option(False, "--dirty", "-d", help="Slice from git-modified files"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    hops: int = typer.Option(3, "--hops", help="Forward dependency hops"),
    reverse_hops: int = typer.Option(1, "--rev", help="Reverse caller hops"),
    full_depth: int = typer.Option(1, "--full-depth", help="Max depth emitted as full code"),
    budget_kb: int | None = typer.Option(None, "--budget-kb", "-b", help="Auto-compress to fit KB budget"),
    mode: str = typer.Option("depth", "--mode", "-m", help="Packing mode: depth | smart | minimal"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout even in TTY"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """2-Tier Context Slicer: saves .supergraph/ctx_*.xml & prints concise Rich receipt."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, surgical = (git_dirty_nodes(sg), {}) if dirty else resolve_targets_with_fns(sg, targets or [])
    if not seeds:
        err_console.print("[red]No targets matched[/red]")
        raise typer.Exit(code=1)
    depths, used_sdk = sg.slice_subgraph(seeds, forward_hops=hops, reverse_hops=reverse_hops)
    label = "git_dirty" if dirty else "_".join(targets or seeds)
    opts = SliceOptions(query=label, seeds=seeds, depths=depths, used_sdk_fns=used_sdk, full_code_max_depth=full_depth, budget_kb=budget_kb, surgical_fns=surgical, mode=mode)
    summary = [f"Seeds: [bold]{len(seeds)}[/bold] · Reachable Nodes: [bold]{len(depths)}[/bold] · Matched SDK Calls: [bold cyan]{len(used_sdk)}[/bold cyan]"]
    persist_and_present(sg.cfg.root, OutputSpec("ctx", label, out, clip, raw, summary), emit_slice_xml(sg, opts))


@app.command("map", rich_help_panel="Architecture & Bricks")
def cmd_map(
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Full-repo map: renders Rich Martin Hub table in TTY AND saves .supergraph/map_repo.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    if sys.stdout.isatty() and not raw and out is None:
        render_pretty_repo_map(sg)
    persist_and_present(sg.cfg.root, OutputSpec("map", "repo", out, clip, raw, ["Full architecture map synced."]), emit_repo_map_xml(sg))


@app.command("sym", rich_help_panel="Architecture & Bricks")
@app.command("symbol", rich_help_panel="Architecture & Bricks")
def cmd_symbol(
    name: str = typer.Argument(..., help="Symbol, function, ENV var, or DB table name"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Semantic symbol trace: prints hits & saves .supergraph/sym_<name>.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    scip_ok, scip_defs, scip_refs = query_scip_symbol(sg.cfg.root, name)
    res_mode = "scip+ast" if scip_ok else "ast-heuristic"
    trace = sg.trace_symbol(name)
    summary = [f"Resolution: [bold magenta]{res_mode}[/bold magenta]"]
    if scip_defs or scip_refs:
        summary.append(f"SCIP exact: [bold green]{len(scip_defs)} defs, {len(scip_refs)} refs[/bold green]")
    summary.extend(f"{k}: [bold cyan]{len(v)}[/bold cyan] ({', '.join(v[:2])})" for k, v in trace.items() if v)
    persist_and_present(sg.cfg.root, OutputSpec("sym", name, out, clip, raw, summary), emit_symbol_xml(sg, name, resolution=res_mode))


@app.command("plan", rich_help_panel="Architecture & Bricks")
@app.command("refactor-plan", rich_help_panel="Architecture & Bricks")
def cmd_refactor_plan(
    targets: list[str] = typer.Argument(..., help="File(s) or screen(s) to plan decomposition for"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Props/Class/Hook planner: renders Rich blueprint in TTY AND saves .supergraph/plan_*.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, targets)
    if not seeds:
        err_console.print(f"[red]No files matched:[/red] {targets}")
        raise typer.Exit(code=1)
    if sys.stdout.isatty() and not raw and out is None:
        render_pretty_inspect(sg, targets, seeds)
    persist_and_present(sg.cfg.root, OutputSpec("plan", "_".join(targets), out, clip, raw), emit_refactor_plan_xml(sg, targets, seeds))


@app.command("blast", rich_help_panel="Architecture & Bricks")
def cmd_blast(
    target: str = typer.Argument(..., help="File path or symbol name"),
    symbol: str = typer.Option("", "--symbol", "-s", help="Kythe-style symbol-level blast radius filter"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Trace upstream callers & impacted tests; saves .supergraph/blast_<target>.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, [target])
    if not seeds:
        err_console.print(f"[red]No files matched:[/red] {target}")
        raise typer.Exit(code=1)
    callers, tests = (symbolic_blast_radius(sg, seeds[0], symbol)[0] if symbol else sg.blast_radius(seeds)), (symbolic_blast_radius(sg, seeds[0], symbol)[1] if symbol else sg.impacted_tests(seeds))
    lines = [f'<supergraph_blast target="{escape(target)}" seeds="{escape(",".join(seeds))}" affected_count="{len(callers)}" tests_count="{len(tests)}">']
    lines.extend(f'  <test_to_run path="{escape(tp)}"/>' for tp in tests)
    lines.extend(f'  <affected path="{escape(p)}" hop="{h}" role="{sg.digraph.nodes[p].get("role", "")}"/>' for p, h in callers)
    lines.append("</supergraph_blast>\n")
    summary = [f"Affected Callers: [bold]{len(callers)}[/bold] · Impacted Tests: [bold green]{len(tests)}[/bold green] ({', '.join(tests[:3])})"]
    persist_and_present(sg.cfg.root, OutputSpec("blast", target, out, clip, raw, summary), "\n".join(lines))


register_ops_commands(app)
register_v3_commands(app)
register_domain_commands(app)
register_brick_commands(app)
register_elite_commands(app)
register_infra_commands(app)
register_lego_commands(app)
register_v5_commands(app)
register_v55_commands(app)

if __name__ == "__main__":
    app()
