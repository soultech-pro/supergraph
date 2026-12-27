from __future__ import annotations

import pathlib
import time
from xml.sax.saxutils import escape
from rich.console import Console

from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.journey_stripe import scan_stripe_reliability
from supergraph.analyzers.model_taint import scan_pysa_taint
from supergraph.graph.hot_graph import get_hot_supergraph


def _filter_by_scope(items: list, scope: set[str] | None) -> list:
    return [f for f in items if f.file in scope] if scope else items


def _format_watch_xml(mode: str, ast_hits: list, pysa_hits: list, stripe_hits: list, tests: list[str]) -> str:
    total = len(ast_hits) + len(pysa_hits) + len(stripe_hits)
    out = [
        f'<supergraph_watch mode="{escape(mode)}" total_alerts="{total}" ast="{len(ast_hits)}" pysa="{len(pysa_hits)}" stripe="{len(stripe_hits)}" impacted_tests="{len(tests)}">',
        *(f'  <alert kind="AST" file="{escape(f.file)}" line="{f.line}">{escape(f.message)}</alert>' for f in ast_hits[:10]),
        *(f'  <alert kind="PYSA" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</alert>' for f in pysa_hits[:10]),
        *(f'  <alert kind="STRIPE" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</alert>' for f in stripe_hits[:10]),
        *(f'  <impacted_test path="{escape(t)}"/>' for t in tests[:10]),
        "</supergraph_watch>\n",
    ]
    return "\n".join(out)


def run_watch_tick(root: pathlib.Path, changed_paths: set[str] | None = None) -> tuple[str, list[str]]:
    """Single Hot-Graph watch check: AST Clean Code + Pysa Taint + Stripe Reliability + impacted tests."""
    sg, mode = get_hot_supergraph(root)
    scope = changed_paths or None
    ast_hits = run_clean_code_audit(sg, scope_paths=scope)
    pysa_hits = _filter_by_scope(scan_pysa_taint(sg), scope)
    stripe_hits = _filter_by_scope(scan_stripe_reliability(sg), scope)
    tests = sg.impacted_tests(sorted(scope)) if scope else []

    total = len(ast_hits) + len(pysa_hits) + len(stripe_hits)
    col = "green" if total == 0 else "yellow"
    summary = [f"Watch ({mode}): [bold {col}]{total} alerts[/bold {col}] (AST={len(ast_hits)}, Pysa={len(pysa_hits)}, Stripe={len(stripe_hits)}) · Impacted Tests: {len(tests)}"]
    return _format_watch_xml(mode, ast_hits, pysa_hits, stripe_hits, tests), summary


def run_watch_loop(root: pathlib.Path, interval: float = 1.0, once: bool = False) -> tuple[str, list[str]]:
    """Continuous Hot-Graph terminal watcher (Ctrl+C to stop, or --once for single snapshot)."""
    xml_text, summary = run_watch_tick(root)
    if once:
        return xml_text, summary
    con = Console()
    con.print(f"[bold gold1]supergraph watch[/bold gold1] active on [cyan]{root}[/cyan] (Ctrl+C to stop)")
    con.print(f"  {summary[0]}")
    try:
        while True:
            time.sleep(interval)
            _, mode = get_hot_supergraph(root)
            if mode.startswith("incremental("):
                xml_text, summary = run_watch_tick(root)
                con.print(f"  [dim]{time.strftime('%H:%M:%S')}[/dim] {summary[0]}")
    except KeyboardInterrupt:
        con.print("[dim]Watch stopped.[/dim]")
    return xml_text, summary
