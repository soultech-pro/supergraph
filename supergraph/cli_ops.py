from __future__ import annotations

import pathlib
import sys
import typer
from rich import box
from rich.console import Console
from rich.table import Table

from supergraph.analyzers.baseline import filter_new_regressions, save_baseline
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.codemod import run_ast_codemod
from supergraph.analyzers.contextual_search import emit_search_evidence_xml, search_contextual_bm25
from supergraph.analyzers.external_tools import run_external_checks
from supergraph.analyzers.ai_scaffolding import build_delta_xml, emit_exports_xml
from supergraph.analyzers.fix_pack import build_fix_pack_xml
from supergraph.analyzers.mission_pack import run_blast_verification
from supergraph.analyzers.workflows import apply_search_replace_blocks, build_blueprint_xml, build_task_split_xml, read_patch_input
from supergraph.analyzers.git_hooks import install_pre_commit_hook
from supergraph.analyzers.evolution import analyze_code_evolution, emit_evolution_xml
from supergraph.analyzers.git_hotspots import analyze_git_hotspots, emit_hotspots_xml, emit_mermaid_diagram
from supergraph.analyzers.sql_auditor import emit_sql_audit_xml, run_sql_and_migration_audit
from supergraph.config import SupergraphConfig
from supergraph.emitters.xml_emitter import emit_audit_xml
from supergraph.graph.builder import build_repo_supergraph
from supergraph.parsers.scip_bridge import sync_scip_index
from supergraph.workspace import (
    OutputSpec,
    ensure_project_workspace,
    git_dirty_nodes,
    persist_and_present,
    resolve_targets_with_fns,
)

err_console = Console(stderr=True)


def _should_fail_gate(strict: bool, ratchet: bool, findings: list, errs: int, t_fails: list[str]) -> bool:
    if not strict:
        return False
    ast_fail = bool(findings) if ratchet else (errs > 0)
    return ast_fail or bool(t_fails)


def cmd_init(
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    agents_md: bool = typer.Option(True, "--agents/--no-agents", help="Create AGENTS.md protocol snippet"),
) -> None:
    """Bootstrap project: creates .supergraph/ workspace (gitignored), baseline snapshot & AGENTS.md."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    ws = ensure_project_workspace(sg.cfg.root)
    base_file = save_baseline(sg.cfg.root, run_clean_code_audit(sg), sg)
    guide_src = (pathlib.Path(__file__).resolve().parent.parent / "AI_AGENT_GUIDE.md").read_text(encoding="utf-8")
    (ws / "AI_PROTOCOL.md").write_text(guide_src, encoding="utf-8")
    if agents_md and not (sg.cfg.root / "AGENTS.md").is_file():
        (sg.cfg.root / "AGENTS.md").write_text(guide_src, encoding="utf-8")
    Console().print(f"[bold green]Initialized Supergraph workspace:[/bold green] {ws} · Baseline: {base_file.name}")


def cmd_diff(
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    ratchet: bool = typer.Option(False, "--ratchet", help="Report ONLY new regressions vs baseline"),
    strict: bool = typer.Option(False, "--strict", help="Exit non-zero on errors"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Pre-commit guardrail on git-changed files + 1-hop neighbors."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    changed = git_dirty_nodes(sg)
    if not changed:
        spec = OutputSpec("gate", "clean", out, False, raw, ["Working tree is clean."])
        persist_and_present(sg.cfg.root, spec, '<supergraph_audit scope="git-diff"><clean_code_findings total="0" errors="0" warnings="0" info="0"/></supergraph_audit>\n')
        return
    scope = set(sg.slice_subgraph(changed, forward_hops=1, reverse_hops=1)[0].keys())
    findings = run_clean_code_audit(sg, scope_paths=scope)
    if ratchet:
        findings, _ = filter_new_regressions(sg.cfg.root, findings)
    tools = run_external_checks(sg.cfg, sg.py_files, sorted(scope))
    errs = sum(1 for f in findings if f.severity == "error")
    t_fails = [t.tool for t in tools if t.exit_code != 0]
    summary = [f"Dirty Files: [bold]{len(changed)}[/bold] · Findings: [bold]{len(findings)}[/bold] (Errors: {errs}) · Failed Tools: [bold]{', '.join(t_fails) or 'None'}[/bold]"]
    persist_and_present(sg.cfg.root, OutputSpec("gate", "dirty", out, False, raw, summary), emit_audit_xml(sg, findings, tools, f"git-diff({len(changed)}f)"))
    if _should_fail_gate(strict, ratchet, findings, errs, t_fails):
        raise typer.Exit(code=1)


def cmd_audit(
    targets: list[str] = typer.Argument(None, help="Optional target(s); omit for full repo"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Fast AST-only Clean Code audit."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    scope_set = set(sg.slice_subgraph(resolve_targets_with_fns(sg, targets)[0], 2, 0)[0]) if targets else None
    findings = run_clean_code_audit(sg, scope_paths=scope_set)
    label = "_".join(targets) if targets else "all"
    summary = [f"Total Findings: [bold]{len(findings)}[/bold] (Errors: {sum(1 for f in findings if f.severity == 'error')}, Warnings: {sum(1 for f in findings if f.severity == 'warn')})"]
    persist_and_present(sg.cfg.root, OutputSpec("audit", label, out, False, raw, summary), emit_audit_xml(sg, findings, None, label))


def cmd_check(
    targets: list[str] = typer.Argument(None, help="Optional target(s); omit for full repo"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Full verification: Supergraph AST audit + Ruff + Vulture + tsc + go vet."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    scope_set = set(sg.slice_subgraph(resolve_targets_with_fns(sg, targets)[0], 2, 0)[0]) if targets else None
    findings = run_clean_code_audit(sg, scope_paths=scope_set)
    tools = run_external_checks(sg.cfg, sg.py_files, sorted(scope_set) if scope_set is not None else None)
    label = "_".join(targets) if targets else "all"
    t_summary = ", ".join(f"{t.tool}={'OK' if t.exit_code == 0 else 'FAIL'}" for t in tools)
    summary = [
        f"AST Findings: [bold]{len(findings)}[/bold] (Errors: {sum(1 for f in findings if f.severity == 'error')}, Warnings: {sum(1 for f in findings if f.severity == 'warn')})",
        f"External Linters: [bold cyan]{t_summary or 'none'}[/bold cyan]",
    ]
    persist_and_present(sg.cfg.root, OutputSpec("check", label, out, False, raw, summary), emit_audit_xml(sg, findings, tools, label))


def cmd_hotspots(
    days: int = typer.Option(90, "--days", "-d", help="Git log lookback window in days"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Git Crime-Scene Analysis: Rich table in TTY + .supergraph/hotspots_*.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    hotspots, temporal = analyze_git_hotspots(sg, days=days)
    if sys.stdout.isatty() and not raw and out is None:
        ht = Table(title=f"Git Crime-Scene Hotspots ({days}d: Commits x Max CC)", box=box.ROUNDED, header_style="bold red")
        for col in ("File", "Role", "Commits", "Max CC", "Hotspot Score"):
            ht.add_column(col, justify="right" if col in ("Commits", "Max CC", "Hotspot Score") else "left")
        for h in hotspots[:15]:
            ht.add_row(h.path, h.role, str(h.commits_90d), str(h.max_cc), f"[bold gold1]{h.hotspot_score}[/bold gold1]")
        Console().print(ht)
    evo_xml = emit_evolution_xml(analyze_code_evolution(sg, days=days))
    xml_out = emit_hotspots_xml(hotspots, temporal, days).replace("</supergraph_hotspots>", f"{evo_xml}\n</supergraph_hotspots>")
    persist_and_present(sg.cfg.root, OutputSpec("hotspots", f"{days}d", out, False, raw), xml_out)


def cmd_diagram(
    targets: list[str] = typer.Argument(..., help="Target(s) for Mermaid flowchart"),
    hops: int = typer.Option(2, "--hops", help="Forward hops"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Mermaid to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw Mermaid to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Layered Mermaid architecture diagram saved to .supergraph/diagram_*.mmd."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, targets)
    if not seeds:
        err_console.print(f"[red]No files matched:[/red] {targets}")
        raise typer.Exit(code=1)
    persist_and_present(sg.cfg.root, OutputSpec("diagram", "_".join(targets), out, clip, raw, None, "mmd"), emit_mermaid_diagram(sg, seeds, hops=hops))


def cmd_baseline(root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root")) -> None:
    """Snapshot current repo findings into .supergraph-baseline.json."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    findings = run_clean_code_audit(sg)
    dest = save_baseline(sg.cfg.root, findings, sg)
    Console().print(f"[green]Saved baseline:[/green] {dest} ({len(findings)} findings fingerprinted)")


def cmd_sql_audit(
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Audit SQLAlchemy models vs Alembic migrations & unindexed ForeignKey columns."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    rep = run_sql_and_migration_audit(sg.cfg, sorted(sg.py_files.keys()))
    summary = [f"ORM Tables: [bold]{len(rep.orm_tables)}[/bold] · Unindexed FKs: [bold yellow]{len(rep.unindexed_fks)}[/bold yellow] · Missing Migrations: [bold red]{len(rep.missing_migrations)}[/bold red]"]
    persist_and_present(sg.cfg.root, OutputSpec("sql_audit", "db", out, clip, raw, summary), emit_sql_audit_xml(rep))


def cmd_codemod(
    pattern: str = typer.Option(..., "--pattern", "-p", help="AST pattern"),
    lang: str = typer.Option("tsx", "--lang", "-l", help="Language: tsx, ts, py, go"),
    rewrite: str | None = typer.Option(None, "--rewrite", "-w", help="AST replacement template"),
    subpath: str = typer.Option(".", "--path", help="Subdirectory or file"),
    apply: bool = typer.Option(False, "--apply", help="Apply rewrite in-place"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Structural AST search & safe codemod powered by Rust ast-grep."""
    xml_text = run_ast_codemod(root.resolve(), lang=lang, pattern=pattern, rewrite=rewrite, subpath=subpath, apply=apply)
    persist_and_present(root.resolve(), OutputSpec("codemod", lang), xml_text)


def cmd_search(
    query: str = typer.Argument(..., help="Natural or technical query"),
    limit: int = typer.Option(8, "--limit", "-n", help="Max ranked CST chunks"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Evidence Packet XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Zero-AI Contextual Retrieval: SQLite FTS5 + Okapi BM25 ranking over CST chunks."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    rev, hits = search_contextual_bm25(sg, query, limit=limit)
    top_preview = [f"• [cyan]{h.file}:{h.start_line}[/cyan] [bold]{h.symbol}[/bold] (BM25={h.score}{', mutates=' + h.mutates if h.mutates else ''})" for h in hits[:5]]
    persist_and_present(sg.cfg.root, OutputSpec("search", query, out, clip, raw, top_preview or ["No chunks matched."]), emit_search_evidence_xml(query, rev, hits))


def cmd_mcp() -> None:
    """Launch native Model Context Protocol (MCP) stdio server."""
    from supergraph.mcp_server import run_mcp_stdio
    run_mcp_stdio()


def cmd_ai_guide(
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy AI Agent Guide to clipboard"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Save & display concise AI Agent operating protocol."""
    guide_path = pathlib.Path(__file__).resolve().parent.parent / "AI_AGENT_GUIDE.md"
    persist_and_present(pathlib.Path(".").resolve(), OutputSpec("ai_guide", "protocol", out, clip, False, None, "md"), guide_path.read_text(encoding="utf-8"))



def cmd_fix_pack(
    log_file: pathlib.Path | None = typer.Option(None, "--log", help="Parse traceback/errors from log file"),
    stdin: bool = typer.Option(False, "--stdin", help="Read traceback/errors from stdin pipe"),
    radius: int = typer.Option(28, "--radius", help="Context lines around each error"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy compact Fix-Pack XML to clipboard"),
    raw: bool = typer.Option(False, "--raw", help="Print raw XML to stdout"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
    out: pathlib.Path | None = typer.Option(None, "--out", "-o", help="Explicit output path"),
) -> None:
    """Sniper Bug-Fix Packet (8-18 KB): extracts ONLY failing files/windows + direct import skeletons."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    log_text = sys.stdin.read() if stdin else (log_file.read_text(encoding="utf-8", errors="ignore") if log_file else None)
    xml_text, summary = build_fix_pack_xml(sg, log_text=log_text, radius=radius)
    persist_and_present(sg.cfg.root, OutputSpec("fix_pack", "errors", out, clip, raw, summary), xml_text)


def cmd_install_hook(
    profile: str = typer.Option("ratchet", "--profile", "-p", help="Hook profile: ratchet | strict"),
    uninstall: bool = typer.Option(False, "--uninstall", help="Remove supergraph block from pre-commit hook"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Non-destructively install or remove .git/hooks/pre-commit guardrail."""
    hook_path, status = install_pre_commit_hook(root.resolve(), profile=profile, uninstall=uninstall)
    Console().print(f"[bold green]Git pre-commit hook {status}:[/bold green] {hook_path}")



def cmd_scip_sync(
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Generate .supergraph/index.scip via scip-typescript / scip-python / scip-go if installed."""
    res = sync_scip_index(root.resolve())
    style = "bold green" if res.ok else "yellow"
    Console().print(f"[{style}][{res.indexer}][/{style}] {res.message}")



def cmd_exports(
    package: str = typer.Argument("@astryxdesign/core", help="NPM package name to inspect"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy XML to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """List exact valid subpath imports from node_modules/<pkg>/package.json."""
    xml_text, summary = emit_exports_xml(root.resolve(), package)
    persist_and_present(root.resolve(), OutputSpec("exports", package, None, clip, False, summary), xml_text)


def cmd_blueprint(
    role: str = typer.Argument(..., help="Architectural role (e.g. FE_05_Screen, FE_03_Organism, BE_Router)"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Blueprint XML to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Generate reference-template XML for creating new screens/routers in 100% project style."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = build_blueprint_xml(sg, role)
    persist_and_present(sg.cfg.root, OutputSpec("blueprint", role, None, clip, False, summary), xml_text)


def cmd_task_split(
    target: str = typer.Argument(..., help="Large file to split into micro-refactoring steps"),
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy Task-Split XML to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Break a 300+ line file into independent micro-tasks via LCOM4 / Hook State Affinity."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds, _ = resolve_targets_with_fns(sg, [target])
    if not seeds:
        err_console.print(f"[red]No file matched:[/red] {target}")
        raise typer.Exit(code=1)
    xml_text, summary = build_task_split_xml(sg, seeds[0])
    persist_and_present(sg.cfg.root, OutputSpec("task_split", target, None, clip, False, summary), xml_text)


def cmd_delta(
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy compact progress delta to clipboard"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Ultra-compact (~1-2 KB) git progress snapshot for syncing long AI chat sessions."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    xml_text, summary = build_delta_xml(sg)
    persist_and_present(sg.cfg.root, OutputSpec("delta", "git", None, clip, False, summary), xml_text)


def cmd_apply(
    from_clip: bool = typer.Option(False, "--clip", "-c", help="Read <<<FILE/<<<SEARCH/===/>>> blocks from clipboard"),
    patch_file: pathlib.Path | None = typer.Option(None, "--file", "-f", help="Read patch blocks from file"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate & preview diff via delta without modifying files"),
    fuzzy: bool = typer.Option(True, "--fuzzy/--no-fuzzy", help="3-tier cascade: exact -> indent-fuzzy -> 042| line-anchor"),
    show_diff: bool = typer.Option(False, "--diff", "-d", help="Render syntax-highlighted delta diff when applying"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Transactionally apply AI <<<FILE/<<<SEARCH/===/>>> blocks (exact + indent-fuzzy + delta preview)."""
    text = read_patch_input(from_clip, patch_file)
    ok, msgs = apply_search_replace_blocks(root.resolve(), text, dry_run=dry_run, show_diff=show_diff, fuzzy=fuzzy)
    style = "bold green" if ok else "bold red"
    Console().print(f"[{style}]{msgs[0]}[/{style}]")
    if not ok:
        raise typer.Exit(code=1)


def cmd_loop(
    clip: bool = typer.Option(False, "--clip", "-c", help="Copy repair_latest.xml to clipboard if verification fails"),
    root: pathlib.Path = typer.Option(pathlib.Path("."), "--root", "-r", help="Project root"),
) -> None:
    """Closed-loop AI repair: runs verify; if anything fails, auto-builds compact repair_latest.xml."""
    sg = build_repo_supergraph(SupergraphConfig.load(root))
    seeds = git_dirty_nodes(sg)
    if not seeds:
        Console().print("[green]Working tree clean — nothing to loop-verify.[/green]")
        return
    v_xml, v_sum, ok = run_blast_verification(sg, seeds, f"loop_{len(seeds)}f", ratchet=True)
    if ok:
        persist_and_present(sg.cfg.root, OutputSpec("loop", "ok", None, False, False, v_sum), v_xml)
        return
    f_xml, f_sum = build_fix_pack_xml(sg, log_text=v_xml)
    persist_and_present(sg.cfg.root, OutputSpec("repair", "latest", None, clip, False, f_sum), f_xml)
    raise typer.Exit(code=1)


def register_ops_commands(app: typer.Typer) -> None:
    panels = {
        "AI Context & Patching": (("search", cmd_search), ("ai-guide", cmd_ai_guide), ("fix-pack", cmd_fix_pack), ("blueprint", cmd_blueprint), ("task-split", cmd_task_split), ("delta", cmd_delta), ("apply", cmd_apply), ("loop", cmd_loop)),
        "Architecture & Bricks": (("exports", cmd_exports),),
        "Flows, Atlas & Infra": (("diagram", cmd_diagram),),
        "Security, Contracts & UX": (("sql-audit", cmd_sql_audit),),
        "Git, Maintenance & CI": (("init", cmd_init), ("gate", cmd_diff), ("diff", cmd_diff), ("audit", cmd_audit), ("check", cmd_check), ("hotspots", cmd_hotspots), ("baseline", cmd_baseline), ("codemod", cmd_codemod), ("install-hook", cmd_install_hook), ("scip-sync", cmd_scip_sync), ("mcp", cmd_mcp)),
    }
    for panel, items in panels.items():
        for name, fn in items:
            app.command(name, rich_help_panel=panel)(fn)
