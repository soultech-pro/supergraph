from __future__ import annotations
from rich.console import Console
from rich.tree import Tree

def render_flow_tree_tty(label: str, depths: dict[str, int], edge_calls: dict[tuple[str, str], list[str]], contracts: list) -> None:
    tree = Tree(f"[bold gold1]⚡ Execution Flow:[/bold gold1] [bold cyan]{label}[/bold cyan] [dim]({len(depths)} surgical nodes)[/dim]")
    by_hop: dict[int, list[str]] = {}
    for p, h in sorted(depths.items(), key=lambda x: (x[1], x[0])):
        by_hop.setdefault(h, []).append(p)
    for h, paths in sorted(by_hop.items()):
        br = tree.add(f"[bold magenta]Hop {h}[/bold magenta]")
        for p in paths[:12]:
            inc = sorted({sym for (_, v), syms in edge_calls.items() if v == p for sym in syms})
            br.add(f"[white]{p}[/white]" + (f" [dim]via {', '.join(inc[:4])}()[/dim]" if inc else ""))
    if contracts:
        cb = tree.add("[bold green]Cross-Stack REST Contracts[/bold green]")
        for c in contracts[:8]:
            cb.add(f"[cyan]{c.fe_fn}[/cyan] -> [bold]{c.method} {c.fe_endpoint}[/bold] -> {c.be_file or 'UNMATCHED'}")
    Console().print(tree)
