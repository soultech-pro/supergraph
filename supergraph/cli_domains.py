from __future__ import annotations

import pathlib
import typer

from supergraph.analyzers.domain_i18n import audit_domain_boundaries, audit_subdomain_i18n
from supergraph.analyzers.i18n_sync import build_i18n_map_xml, sync_i18n_catalogs
from supergraph.analyzers.security_contracts import run_contracts_v2_audit, run_security_audit
from supergraph.analyzers.ux_auditor import run_ux_audit
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import OutputSpec, persist_and_present


def _emit_domain_result(root: pathlib.Path, spec: OutputSpec, res: tuple, strict: bool = False) -> None:
    spec.summary_lines = res[1]
    persist_and_present(root.resolve(), spec, res[0])
    if strict and len(res) > 2 and res[2] > 0:
        raise typer.Exit(code=1)


def cmd_boundaries(strict: bool = typer.Option(False, "--strict"), clip: bool = typer.Option(False, "--clip", "-c"), raw: bool = typer.Option(False, "--raw"), root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r")) -> None:
    """DDD Subdomain Facade Encapsulation & Cross-Package Coupling Matrix."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    _emit_domain_result(sg.cfg.root, OutputSpec("boundaries", "ddd", None, clip, raw), audit_domain_boundaries(sg), strict)


def cmd_i18n(
    sync: bool = typer.Option(False, "--sync", help="Scaffold missing locale parity & code keys into JSON catalogs"),
    usage_map: bool = typer.Option(False, "--map", help="Emit full key -> screen/module rendering map"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview --sync key scaffolding without writing JSON"),
    clip: bool = typer.Option(False, "--clip", "-c"),
    raw: bool = typer.Option(False, "--raw"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r"),
) -> None:
    """Subdomain & Centralized Multilingual Hub: Parity Audit, Usage Map (`--map`) & Auto-Scaffold (`--sync`)."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    if sync:
        res = sync_i18n_catalogs(sg, dry_run=dry_run)
        _emit_domain_result(sg.cfg.root, OutputSpec("i18n_sync", "preview" if dry_run else "applied", None, clip, raw), res)
    elif usage_map:
        _emit_domain_result(sg.cfg.root, OutputSpec("i18n_map", "usage", None, clip, raw), build_i18n_map_xml(sg))
    else:
        _emit_domain_result(sg.cfg.root, OutputSpec("i18n", "locales", None, clip, raw), audit_subdomain_i18n(sg))


def cmd_sec(strict: bool = typer.Option(False, "--strict"), clip: bool = typer.Option(False, "--clip", "-c"), raw: bool = typer.Option(False, "--raw"), root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r")) -> None:
    """Polyglot AppSec Scan: Unprotected Mutating Routes, DTO Secret Leaks, SQLi, shell=True, XSS & CORS."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    _emit_domain_result(sg.cfg.root, OutputSpec("sec", "appsec", None, clip, raw), run_security_audit(sg), strict)


def cmd_contracts(clip: bool = typer.Option(False, "--clip", "-c"), raw: bool = typer.Option(False, "--raw"), root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r")) -> None:
    """Bidirectional Contract Audit: Request/Response DTO field parity & Backend HTTP error paths."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    _emit_domain_result(sg.cfg.root, OutputSpec("contracts", "v2", None, clip, raw), run_contracts_v2_audit(sg))


def cmd_ux(clip: bool = typer.Option(False, "--clip", "-c"), raw: bool = typer.Option(False, "--raw"), root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r")) -> None:
    """Deterministic UI/UX & WCAG 2.2 AA AST Inspector (Async State Triad, a11y, Screen Cognitive Load)."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    _emit_domain_result(sg.cfg.root, OutputSpec("ux", "ui", None, clip, raw), run_ux_audit(sg))


def register_domain_commands(app: typer.Typer) -> None:
    for name, fn in (("boundaries", cmd_boundaries), ("i18n", cmd_i18n), ("sec", cmd_sec), ("contracts", cmd_contracts), ("ux", cmd_ux)):
        app.command(name, rich_help_panel="Security, Contracts & UX")(fn)
