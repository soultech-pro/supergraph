from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from xml.sax.saxutils import escape
import networkx as nx

from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.graph.builder import RepoSupergraph


@dataclass(frozen=True)
class MainSeqItem:
    path: str
    abstractness: float
    instability: float
    distance: float
    zone: str


def compute_dominator_spofs(sg: RepoSupergraph) -> list[tuple[str, int]]:
    """Use compiler immediate dominator tree to find Single Points of Failure."""
    g = sg.digraph
    if g.number_of_nodes() < 3:
        return []
    aug = g.copy()
    v_root = "__SG_VIRTUAL_ROOT__"
    aug.add_node(v_root)
    roots = [n for n in g.nodes() if g.in_degree(n) == 0] or list(g.nodes())[:1]
    for r in roots:
        aug.add_edge(v_root, r)
    idom = nx.immediate_dominators(aug, v_root)
    dom_children: dict[str, list[str]] = defaultdict(list)
    for node, parent in idom.items():
        if parent != v_root and node != v_root:
            dom_children[parent].append(node)
    spofs = [(p, len(ch)) for p, ch in dom_children.items() if len(ch) >= 2]
    return sorted(spofs, key=lambda x: (-x[1], x[0]))[:15]


def compute_betweenness_bridges(sg: RepoSupergraph) -> list[tuple[str, float]]:
    """Find hidden bridge modules gluing separate domains via betweenness centrality."""
    if sg.digraph.number_of_nodes() < 4:
        return []
    bc = nx.betweenness_centrality(sg.digraph, normalized=True)
    bridges = [(p, round(score, 4)) for p, score in bc.items() if score >= 0.02]
    return sorted(bridges, key=lambda x: (-x[1], x[0]))[:12]


def _folder_group(path: str) -> str:
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) >= 3 else parts[0]


def compute_louvain_alignment(sg: RepoSupergraph) -> tuple[int, float, list[tuple[int, int, str]]]:
    """Compare natural Louvain graph communities against folder structure (false modularity detector)."""
    undir = sg.digraph.to_undirected()
    if undir.number_of_nodes() < 4 or undir.number_of_edges() == 0:
        return 0, 1.0, []
    comms = nx.community.louvain_communities(undir, seed=42)
    aligned, total = 0, 0
    rows: list[tuple[int, int, str]] = []
    for idx, members in enumerate(sorted(comms, key=len, reverse=True), 1):
        folders = Counter(_folder_group(m) for m in members)
        dom_folder, dom_cnt = folders.most_common(1)[0]
        aligned += dom_cnt
        total += len(members)
        rows.append((idx, len(members), f"{dom_folder} ({round(100 * dom_cnt / len(members))}%)"))
    return len(comms), round(aligned / max(1, total), 2), rows[:10]


def _module_abstractness(sg: RepoSupergraph, path: str) -> float:
    syms = sg.unit_symbols(path)
    if not syms:
        return 0.0
    abstract_cnt = sum(1 for s in syms if getattr(s, "is_protocol", False) or getattr(s, "kind", "") in ("interface", "type"))
    return round(abstract_cnt / len(syms), 2)


def compute_main_sequence(sg: RepoSupergraph) -> list[MainSeqItem]:
    """Compute Robert C. Martin Main Sequence D = |A + I - 1| (Zone of Pain / Uselessness)."""
    items: list[MainSeqItem] = []
    for p in sorted(sg.digraph.nodes()):
        if "test" in p.lower():
            continue
        ca, ce, inst = sg.martin_metrics(p)
        if ca + ce < 3:
            continue
        abstr = _module_abstractness(sg, p)
        dist = round(abs(abstr + inst - 1.0), 2)
        zone = "ZONE_OF_PAIN" if (abstr <= 0.15 and inst <= 0.25 and ca >= 3) else ("ZONE_OF_USELESSNESS" if (abstr >= 0.75 and inst >= 0.75) else "BALANCED")
        if zone != "BALANCED" or dist >= 0.55:
            items.append(MainSeqItem(p, abstr, inst, dist, zone))
    return sorted(items, key=lambda x: (-x.distance, x.path))[:15]


def _check_fitness_lcom4(sg: RepoSupergraph) -> list[str]:
    lim = sg.cfg.fitness_max_lcom4
    if lim <= 0:
        return []
    out: list[str] = []
    for p in sorted(sg.digraph.nodes()):
        if "test" not in p.lower() and sg.digraph.nodes[p].get("lines", 0) >= 120:
            cl_cnt = len(compute_split_clusters(sg, p))
            if cl_cnt > lim:
                out.append(f"FITNESS_LCOM4: {p} has {cl_cnt} clusters > {lim}")
    return out


def _check_fitness_untested_hubs(sg: RepoSupergraph) -> list[str]:
    ca_lim = sg.cfg.fitness_require_tests_ca
    if ca_lim <= 0:
        return []
    return [
        f"FITNESS_UNTESTED_HUB: {p} (Ca={sg.digraph.in_degree(p)}) has 0 impacted tests"
        for p in sorted(sg.digraph.nodes())
        if sg.digraph.in_degree(p) >= ca_lim and not sg.impacted_tests([p])
    ]


def evaluate_fitness_functions(sg: RepoSupergraph) -> list[str]:
    """Evaluate declarative [fitness] architectural contracts from .supergraph.toml."""
    viols: list[str] = []
    cycles = sg.find_cycles() if sg.cfg.fitness_forbid_cycles else []
    if cycles:
        viols.append(f"FITNESS_CYCLES: {len(cycles)} circular dependency chain(s) forbidden")
    if sg.cfg.fitness_max_distance < 1.0:
        viols.extend(
            f"FITNESS_MAIN_SEQ: {m.path} D={m.distance} > {sg.cfg.fitness_max_distance} ({m.zone})"
            for m in compute_main_sequence(sg) if m.distance > sg.cfg.fitness_max_distance
        )
    viols.extend(_check_fitness_lcom4(sg))
    viols.extend(_check_fitness_untested_hubs(sg))
    return viols


def run_graph_mri(sg: RepoSupergraph) -> tuple[str, list[str]]:
    """Architecture MRI: Dominator SPOFs, Betweenness Bridges, Louvain Alignment & Martin Main Sequence."""
    spofs = compute_dominator_spofs(sg)
    bridges = compute_betweenness_bridges(sg)
    comm_cnt, alignment, comm_rows = compute_louvain_alignment(sg)
    main_seq = compute_main_sequence(sg)
    fitness_viols = evaluate_fitness_functions(sg)

    out = [f'<supergraph_mri spofs="{len(spofs)}" bridges="{len(bridges)}" louvain_communities="{comm_cnt}" folder_alignment="{alignment}" main_seq_alerts="{len(main_seq)}" fitness_violations="{len(fitness_viols)}">']
    out.append("  <dominator_spofs>")
    out.extend(f'    <spof path="{escape(p)}" dominated_modules="{cnt}"/>' for p, cnt in spofs)
    out.extend(["  </dominator_spofs>", "  <betweenness_bridges>"])
    out.extend(f'    <bridge path="{escape(p)}" centrality="{sc}"/>' for p, sc in bridges)
    out.extend(["  </betweenness_bridges>", "  <louvain_communities>"])
    out.extend(f'    <community id="{cid}" size="{sz}" dominant_folder="{escape(df)}"/>' for cid, sz, df in comm_rows)
    out.extend(["  </louvain_communities>", "  <main_sequence_zones>"])
    out.extend(f'    <module path="{escape(m.path)}" A="{m.abstractness}" I="{m.instability}" D="{m.distance}" zone="{m.zone}"/>' for m in main_seq)
    out.extend(["  </main_sequence_zones>", "  <fitness_violations>"])
    out.extend(f"    <violation>{escape(v)}</violation>" for v in fitness_viols)
    out.extend(["  </fitness_violations>", "</supergraph_mri>\n"])

    summary = [
        f"Dominator SPOFs: [bold yellow]{len(spofs)}[/bold yellow] · Bridges: [bold cyan]{len(bridges)}[/bold cyan] · Louvain Alignment: [bold green]{int(alignment * 100)}%[/bold green] ({comm_cnt} clusters) · MainSeq Alerts: [bold]{len(main_seq)}[/bold]",
    ]
    return "\n".join(out), summary
