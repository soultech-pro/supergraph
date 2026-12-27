from __future__ import annotations

from xml.sax.saxutils import escape
import networkx as nx

from supergraph.graph.builder import RepoSupergraph


def _count_cycles(g: nx.DiGraph) -> int:
    return sum(1 for _ in nx.simple_cycles(g))


def run_what_if(sg: RepoSupergraph, action: str, arg1: str, arg2: str = "") -> tuple[str, list[str]]:
    """In-memory refactoring simulator (cut <src> <dst> | drop <node>): evaluates cycles & blast delta without touching disk."""
    g_sim = sg.digraph.copy()
    before_cycles = _count_cycles(sg.digraph)
    before_edges = sg.digraph.number_of_edges()

    if action == "cut":
        s1 = sg.resolve_query_targets(arg1)
        s2 = sg.resolve_query_targets(arg2)
        if not (s1 and s2) or not g_sim.has_edge(s1[0], s2[0]):
            return f'<supergraph_what_if action="cut" status="edge_not_found" src="{escape(arg1)}" dst="{escape(arg2)}"/>\n', ["[yellow]Edge not found in graph[/yellow]"]
        g_sim.remove_edge(s1[0], s2[0])
        desc = f"cut {s1[0]} -> {s2[0]}"
    elif action == "drop":
        s1 = sg.resolve_query_targets(arg1)
        if not s1 or s1[0] not in g_sim:
            return f'<supergraph_what_if action="drop" status="node_not_found" target="{escape(arg1)}"/>\n', ["[yellow]Node not found in graph[/yellow]"]
        g_sim.remove_node(s1[0])
        desc = f"drop {s1[0]}"
    else:
        return f'<supergraph_what_if error="Unknown action: {escape(action)}"/>\n', ["[red]Use: cut <src> <dst> | drop <node>[/red]"]

    after_cycles = _count_cycles(g_sim)
    after_edges = g_sim.number_of_edges()
    out = (
        f'<supergraph_what_if action="{escape(action)}" simulation="{escape(desc)}" '
        f'cycles_before="{before_cycles}" cycles_after="{after_cycles}" '
        f'edges_before="{before_edges}" edges_after="{after_edges}"/>\n'
    )
    summary = [f"What-If [bold cyan]{desc}[/bold cyan] · Cycles: {before_cycles} -> {after_cycles} · Edges: {before_edges} -> {after_edges}"]
    return out, summary


def _external_imports_for(sg: RepoSupergraph, path: str) -> set[str]:
    if path in sg.ts_files:
        return {i.split("/")[0] for i in sg.ts_files[path].imports_raw if not i.startswith((".", "@/"))}
    if path in sg.py_files:
        return {i.split(".")[0] for i in sg.py_files[path].imports_raw if i and not i.startswith(".")}
    return set()


def _transitive_weight(sg: RepoSupergraph, seed: str) -> tuple[int, int, int]:
    reach = nx.descendants(sg.digraph, seed) | {seed}
    total_lines = sum(sg.digraph.nodes[n].get("lines", 0) for n in reach)
    ext_pkgs: set[str] = set()
    for n in reach:
        ext_pkgs |= _external_imports_for(sg, n)
    return len(reach), total_lines, len(ext_pkgs)


def run_weight_budget(sg: RepoSupergraph, target: str = "") -> tuple[str, list[str]]:
    """Compute transitive import weight (modules, LOC, external packages) for screens & entrypoints."""
    if target:
        seeds = sg.resolve_query_targets(target)
    else:
        seeds = [
            p for p in sorted(sg.digraph.nodes())
            if sg.digraph.nodes[p].get("role") in ("FE_05_Screen", "BE_Router", "GO_Cmd") or p.endswith(("cli.py", "App.tsx", "main.py"))
        ]
    rows = [(p, *_transitive_weight(sg, p)) for p in seeds]
    rows.sort(key=lambda x: (-x[2], -x[1], x[0]))

    out = [f'<supergraph_weight targets="{len(rows)}">']
    for p, mods, loc, ext_cnt in rows[:20]:
        out.append(f'  <entrypoint path="{escape(p)}" transitive_modules="{mods}" transitive_lines="{loc}" external_packages="{ext_cnt}"/>')
    out.append("</supergraph_weight>\n")
    top_str = f"{rows[0][0]} ({rows[0][2]}L, {rows[0][1]} mods)" if rows else "none"
    return "\n".join(out), [f"Weight Audited: [bold cyan]{len(rows)}[/bold cyan] entrypoints · Heaviest: [bold yellow]{top_str}[/bold yellow]"]
