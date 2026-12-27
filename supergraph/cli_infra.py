from __future__ import annotations

import pathlib
import typer

from supergraph.analyzers.git_stack import manage_worktree, run_stacked_diffs
from supergraph.analyzers.infra_graph import run_infra_audit
from supergraph.analyzers.tool_orchestrator import try_render_d2_svg
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, ensure_project_workspace, persist_and_present


def cmd_infra(
    d2: bool = typer.Option(False, "--d2", help="Also emit D2 runtime topology diagram (.d2 / .svg)"),
    strict: bool = typer.Option(False, "--strict", help="Exit 1 on critical Dockerfile/infra findings"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Docker & Runtime Graph: Compose topology, 3-tier ENV parity & Dockerfile production hardening."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, d2_text, summary, crit = run_infra_audit(sg)
    if d2 and d2_text:
        diag_dir = ensure_project_workspace(sg.cfg.root) / "diagrams"
        diag_dir.mkdir(parents=True, exist_ok=True)
        d2_p = diag_dir / "infra_runtime.d2"
        d2_p.write_text(d2_text, encoding="utf-8")
        svg_p = try_render_d2_svg(d2_p)
        summary.append("D2 Infra: [bold cyan].supergraph/diagrams/infra_runtime.d2[/bold cyan]" + (f" (+{svg_p.name})" if svg_p else ""))
    persist_and_present(sg.cfg.root, OutputSpec("infra", "docker", None, clip, raw, summary), xml_text)
    if strict and crit > 0:
        raise typer.Exit(code=1)


def cmd_stack(
    prefix: str = typer.Option("feat", "--prefix", "-p", help="Conventional commit prefix for stacked layers"),
    apply: bool = typer.Option(False, "--apply", help="Create bottom-up atomic git commits per layer"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Meta Stacked Micro-Diffs: partition dirty files into bottom-up atomic layer commits."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_stacked_diffs(sg, prefix=prefix, apply=apply)
    persist_and_present(sg.cfg.root, OutputSpec("stack", "applied" if apply else "plan", None, clip, raw, summary), xml_text)


def cmd_worktree(
    action: str = typer.Argument("list", help="Action: list | add | remove"),
    name: str = typer.Argument("", help="Sandbox name (required for add/remove)"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Isolated Git Worktree Sandboxes sharing Supergraph baseline & config for parallel tasks/agents."""
    xml_text, summary = manage_worktree(root, action=action, name=name)
    persist_and_present(root.resolve(), OutputSpec("worktree", action, None, False, False, summary), xml_text)


def register_infra_commands(app: typer.Typer) -> None:
    app.command("infra", rich_help_panel="Flows, Atlas & Infra")(cmd_infra)
    app.command("stack", rich_help_panel="Git, Maintenance & CI")(cmd_stack)
    app.command("worktree", rich_help_panel="Git, Maintenance & CI")(cmd_worktree)
