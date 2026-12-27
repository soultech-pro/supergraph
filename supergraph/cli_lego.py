from __future__ import annotations

import pathlib
import typer

from supergraph.analyzers.harvester import harvest_donor_atlas, harvest_transplant_passport
from supergraph.analyzers.lego_ops import run_lego_move, run_lego_swap, run_lego_unify
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present, resolve_targets_with_fns


def cmd_harvest(
    repo: str = typer.Argument(..., help="GitHub owner/repo, URL, or local donor repository path"),
    target: str = typer.Argument("", help="Donor brick/screen name to extract (omit with --atlas)"),
    atlas: bool = typer.Option(False, "--atlas", "-a", help="Rank cleanest reusable bricks in donor repo"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """GitHub Brick Harvester: shallow-clone donor repo & generate Transplant Passport adapted to local stack."""
    if atlas or not target:
        xml_text, summary = harvest_donor_atlas(repo)
        persist_and_present(root.resolve(), OutputSpec("harvest", f"atlas_{repo}", None, clip, raw, summary), xml_text)
        return
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = harvest_transplant_passport(sg, repo, target)
    persist_and_present(sg.cfg.root, OutputSpec("harvest", f"{repo}_{target}", None, clip, raw, summary), xml_text)


def cmd_lego(
    action: str = typer.Argument(..., help="Operation: unify | move | swap"),
    arg1: str = typer.Argument("", help="Source file (move) or Protocol/Interface name (swap)"),
    arg2: str = typer.Argument("", help="Destination relative path (for move)"),
    apply: bool = typer.Option(False, "--apply", help="Apply file move & caller import rewrites with rollback"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Brick Lego Operations: unify duplicate bricks, move bricks with import rewrites, or list swappable adapters."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    if action == "unify":
        xml_text, summary = run_lego_unify(sg)
    elif action == "swap":
        xml_text, summary = run_lego_swap(sg, arg1)
    elif action == "move":
        seeds, _ = resolve_targets_with_fns(sg, [arg1])
        src_rel = seeds[0] if seeds else arg1
        xml_text, summary = run_lego_move(sg, src_rel, arg2, apply=apply)
    else:
        xml_text, summary = f'<supergraph_lego error="Unknown action: {action}"/>\n', [f"[red]Unknown lego action:[/red] {action} (use unify | move | swap)"]
    persist_and_present(sg.cfg.root, OutputSpec("lego", f"{action}_{arg1 or 'all'}", None, clip, False, summary), xml_text)


def register_lego_commands(app: typer.Typer) -> None:
    app.command("harvest", rich_help_panel="Architecture & Bricks")(cmd_harvest)
    app.command("lego", rich_help_panel="Architecture & Bricks")(cmd_lego)
