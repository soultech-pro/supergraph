from __future__ import annotations

import pathlib
import typer

from supergraph.analyzers.brief_compiler import build_role_brief_xml
from supergraph.analyzers.journey_stripe import run_journey_matrix
from supergraph.analyzers.model_taint import run_model_xray
from supergraph.analyzers.watcher import run_watch_loop
from supergraph.parsers.rust_prisma_parser import run_rust_and_schema_scan
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present


def _emit_v55(root: pathlib.Path, cmd: str, slug: str, flags: tuple[bool, bool], res: tuple[str, list[str]]) -> None:
    persist_and_present(root.resolve(), OutputSpec(cmd, slug, None, flags[0], flags[1], res[1]), res[0])


def cmd_model(
    entity: str = typer.Argument(..., help="Business entity / model name (e.g. Order, Subscription, User)"),
    strict: bool = typer.Option(False, "--strict", help="Exit 1 if Enum State Machine Drift or Pysa Taint alerts exist"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Entity Lifecycle X-Ray: DB/DTO schema, Enum State Machine Drift (BE <-> FE) & Meta Pysa PII/Taint."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = run_model_xray(sg, entity)
    _emit_v55(sg.cfg.root, "model", entity, (clip, raw), (xml_text, summary))
    if strict and ('state_drifts="0"' not in xml_text or 'taint_alerts="0"' not in xml_text):
        raise typer.Exit(code=1)


def cmd_journey(
    target: str = typer.Argument(..., help="Screen, Router, or Function to audit Happy Path + Sad Path"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Happy Path + Sad Path Matrix: Flow + HTTP Error Codes + UX Triad + Events + Stripe Reliability."""
    _emit_v55(root, "journey", target, (clip, raw), run_journey_matrix(build_repo_supergraph(SupergraphConfig.load(root)), target))


def cmd_brief(
    target: str = typer.Argument("", help="Optional target screen, entity, or module"),
    role: str = typer.Option("architect", "--role", help="AI Role: architect | ui-ux | feature | qa"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Role-Based AI Brief Compiler: 1 self-contained dossier XML for web-chat AI or MCP agents."""
    _emit_v55(root, "brief", f"{role}_{target or 'repo'}", (clip, raw), build_role_brief_xml(build_repo_supergraph(SupergraphConfig.load(root)), role=role, target=target))




def cmd_watch(
    once: bool = typer.Option(False, "--once", help="Run a single Hot-Graph watch tick and exit"),
    interval: float = typer.Option(1.0, "--interval", help="Polling interval in seconds"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Live Hot-Graph Terminal Watcher: checks Clean Code + Pysa + Stripe + impacted tests on file save."""
    xml_text, summary = run_watch_loop(root.resolve(), interval=interval, once=once)
    persist_and_present(root.resolve(), OutputSpec("watch", "live", None, False, False, summary), xml_text)


def cmd_schema(
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Scan Rust (.rs) modules and Prisma/SQL (.prisma, .sql) schemas."""
    xml_text, summary = run_rust_and_schema_scan(root.resolve())
    persist_and_present(root.resolve(), OutputSpec("schema", "polyglot", None, clip, raw, summary), xml_text)


def register_v55_commands(app: typer.Typer) -> None:
    app.command("model", rich_help_panel="Architecture & Bricks")(cmd_model)
    app.command("journey", rich_help_panel="Flows, Atlas & Infra")(cmd_journey)
    app.command("brief", rich_help_panel="AI Context & Patching")(cmd_brief)
    app.command("watch", rich_help_panel="Git, Maintenance & CI")(cmd_watch)
    app.command("schema", rich_help_panel="Flows, Atlas & Infra")(cmd_schema)
