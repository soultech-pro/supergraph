from __future__ import annotations

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.tree import Tree

from supergraph.analyzers.clean_code import AuditFinding, run_clean_code_audit
from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.refactor_advisor import FileRefactorBlueprint, build_file_refactor_blueprint
from supergraph.graph.builder import RepoSupergraph, pure_python_pagerank

STATUS_STYLES = {
    "UNUSED": "[bold red]UNUSED[/bold red]",
    "DRILLED_ONLY": "[yellow]DRILLED_ONLY[/yellow]",
    "LOCAL_AND_DRILLED": "[cyan]LOCAL+DRILLED[/cyan]",
    "LOCAL": "[green]LOCAL[/green]",
}
SEV_BADGES = {"error": "[bold red]ERR[/bold red]", "warn": "[yellow]WARN[/yellow]", "info": "[dim]INFO[/dim]"}


def render_progress_bar(pct: float, width: int = 10) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    col = "green" if clamped >= 65 else ("yellow" if clamped >= 35 else "red")
    return f"[{col}]{'█' * filled}{'░' * (width - filled)}[/{col}] {clamped:4.0f}%"


def format_instability_bar(inst: float) -> str:
    col = "green" if inst <= 0.2 else ("yellow" if inst <= 0.7 else "cyan")
    filled = int(round(inst * 5))
    return f"[{col}]{'▪' * filled}{'·' * (5 - filled)} {inst:.2f}[/{col}]"


def _print_props_table(con: Console, bp: FileRefactorBlueprint) -> None:
    if not bp.props_matrix:
        return
    pt = Table(title=f"React Props Anatomy: {bp.props_name} ({len(bp.props_matrix)} props)", box=box.ROUNDED, header_style="bold cyan")
    for col in ("Prop", "Kind", "Reads", "Diagnosis", "Forwarded To Children"):
        pt.add_column(col, justify="right" if col == "Reads" else "left")
    for pd in bp.props_matrix:
        kind = "callback" if pd.is_callback else ("opt" if pd.optional else "req")
        pt.add_row(pd.name, kind, str(pd.reads), STATUS_STYLES.get(pd.status, pd.status), ", ".join(pd.forwarded_to) or "—")
    con.print(pt)


def _print_blueprint_tree(con: Console, bp: FileRefactorBlueprint, clusters: list[list[str]]) -> None:
    if not bp.suggestions and len(clusters) <= 1:
        return
    tree = Tree("[bold gold1]🔧 Deterministic Refactoring & Extraction Blueprint[/bold gold1]")
    if len(clusters) > 1:
        cl_b = tree.add(f"[cyan]LCOM4 Intra-File Cohesion Clusters ({len(clusters)} independent groups)[/cyan]")
        for i, cl in enumerate(clusters[:6], 1):
            cl_b.add(f"Cluster #{i}: [white]{', '.join(cl)}[/white]")
    for item in bp.suggestions:
        node = tree.add(f"[bold green][{item.kind}][/bold green] {item.title}")
        node.add(f"[dim]{item.rationale}[/dim]")
        if item.members:
            node.add(f"Members: [cyan]{', '.join(item.members[:14])}[/cyan]")
    con.print(tree)


def _print_findings_and_tests(con: Console, findings: list[AuditFinding], tests: list[str]) -> None:
    if findings:
        ft = Table(title=f"Clean Code Findings in Subgraph ({len(findings)})", box=box.SIMPLE_HEAVY, header_style="bold magenta")
        for col in ("Sev", "Rule", "Location", "Detail"):
            ft.add_column(col)
        for f in findings[:25]:
            ft.add_row(SEV_BADGES.get(f.severity, f.severity), f.rule, f"{f.file}:{f.line}", f.message)
        con.print(ft)
    if tests:
        con.print(Panel("\n".join(f"• [green]{t}[/green]" for t in tests[:12]), title="Verification Tests (Blast Radius)", border_style="green"))


def render_pretty_inspect(sg: RepoSupergraph, targets: list[str], seeds: list[str]) -> None:
    con = Console()
    depths, _ = sg.slice_subgraph(seeds, forward_hops=2, reverse_hops=1)
    findings = run_clean_code_audit(sg, scope_paths=set(depths.keys()))
    tests = sg.impacted_tests(seeds)
    con.print(Panel.fit(f"[bold gold1]SUPERGRAPH v1.3[/bold gold1] · Target: [bold cyan]{', '.join(targets)}[/bold cyan] · Subgraph: [bold]{len(depths)}[/bold] files · Tests: [bold green]{len(tests)}[/bold green]", border_style="gold1"))
    for seed in seeds:
        bp = build_file_refactor_blueprint(sg, seed)
        mi_col = "green" if bp.maintainability_index >= 65 else ("yellow" if bp.maintainability_index >= 40 else "red")
        con.print(f"\n[bold white]📄 {bp.path}[/bold white]  [dim]({bp.role} · {bp.lines}L · Ca={bp.ca} Ce={bp.ce} I={bp.instability} · MI=[{mi_col}]{bp.maintainability_index}[/{mi_col}])[/dim]")
        _print_props_table(con, bp)
        _print_blueprint_tree(con, bp, compute_split_clusters(sg, seed))
    _print_findings_and_tests(con, findings, tests)


def render_pretty_repo_map(sg: RepoSupergraph) -> None:
    con = Console()
    top_hubs = sorted(pure_python_pagerank(sg.digraph).items(), key=lambda x: x[1], reverse=True)[:14]
    matched = sum(1 for c in sg.contracts if c.be_file)
    con.print(Panel.fit(
        f"[bold gold1]SUPERGRAPH REPO MAP[/bold gold1] · [cyan]{sg.cfg.root.name}[/cyan]\n"
        f"TS/TSX: [bold]{len(sg.ts_files)}[/bold] · Python: [bold]{len(sg.py_files)}[/bold] · Go: [bold]{len(sg.go_files)}[/bold] · "
        f"Edges: [bold]{sg.digraph.number_of_edges()}[/bold] · REST: [bold green]{matched}/{len(sg.contracts)}[/bold green] · "
        f"Cycles: [bold green]{len(sg.find_cycles())}[/bold green] · Unused Exports: [yellow]{len(sg.find_dead_ts_exports())}[/yellow]",
        border_style="gold1",
    ))
    ht = Table(title="Top Architectural Hubs (Robert C. Martin Stability Metrics)", box=box.ROUNDED, header_style="bold cyan")
    for col in ("Module Path", "Role", "Ca (Callers)", "Ce (Callees)", "Instability I"):
        ht.add_column(col, justify="right" if "(" in col or "I" in col else "left")
    for path, _ in top_hubs:
        ca, ce, inst = sg.martin_metrics(path)
        ht.add_row(path, sg.digraph.nodes[path].get("role", ""), str(ca), str(ce), format_instability_bar(inst))
    con.print(ht)
