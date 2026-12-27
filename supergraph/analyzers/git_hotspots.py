from __future__ import annotations

import subprocess
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph


@dataclass
class HotspotItem:
    path: str
    role: str
    lines: int
    commits_90d: int
    max_cc: int
    hotspot_score: int


@dataclass
class TemporalPair:
    file_a: str
    file_b: str
    co_commits: int
    has_direct_edge: bool


def _max_file_cc(sg: RepoSupergraph, path: str) -> int:
    if path in sg.ts_files and sg.ts_files[path].symbols:
        return max(s.complexity for s in sg.ts_files[path].symbols)
    if path in sg.py_files and sg.py_files[path].symbols:
        vals = [s.complexity for s in sg.py_files[path].symbols if not s.is_protocol]
        return max(vals) if vals else 1
    return 1


def _parse_git_batches(stdout: str, sg: RepoSupergraph) -> tuple[Counter[str], Counter[tuple[str, str]]]:
    f_cnt: Counter[str] = Counter()
    p_cnt: Counter[tuple[str, str]] = Counter()
    batch: set[str] = set()
    for line in stdout.splitlines() + ["---COMMIT---"]:
        s = line.strip()
        if s != "---COMMIT---":
            if s:
                batch.add(s)
            continue
        valid = sorted(f for f in batch if f in sg.digraph and "test" not in f.lower())
        f_cnt.update(valid)
        if 2 <= len(valid) <= 18:
            p_cnt.update(combinations(valid, 2))
        batch = set()
    return f_cnt, p_cnt


def analyze_git_hotspots(sg: RepoSupergraph, days: int = 90) -> tuple[list[HotspotItem], list[TemporalPair]]:
    res = subprocess.run(["git", "log", f"--since={days}.days", "--name-only", "--pretty=format:---COMMIT---"], cwd=sg.cfg.root, capture_output=True, text=True)
    if res.returncode != 0:
        return [], []
    f_cnt, p_cnt = _parse_git_batches(res.stdout, sg)
    hotspots = [
        HotspotItem(path=p, role=sg.digraph.nodes[p].get("role", ""), lines=sg.digraph.nodes[p].get("lines", 0), commits_90d=c, max_cc=_max_file_cc(sg, p), hotspot_score=c * _max_file_cc(sg, p))
        for p, c in f_cnt.items()
    ]
    hotspots.sort(key=lambda x: x.hotspot_score, reverse=True)
    temporal = [
        TemporalPair(file_a=a, file_b=b, co_commits=cnt, has_direct_edge=(sg.digraph.has_edge(a, b) or sg.digraph.has_edge(b, a)))
        for (a, b), cnt in p_cnt.most_common(20) if cnt >= 3
    ]
    return hotspots[:20], temporal[:15]


def _render_mermaid_subgraph(title: str, group: list[str], id_map: dict[str, str], sg: RepoSupergraph) -> list[str]:
    if not group:
        return []
    out = [f"  subgraph {title}"]
    for p in group:
        out.append(f'    {id_map[p]}["{p.split("/")[-1]}\n({sg.digraph.nodes[p].get("role", "")})"]')
    out.append("  end")
    return out


def _format_mermaid_edge(u_id: str, v_id: str, edge: dict) -> str:
    if edge.get("kind") != "rest":
        return f"  {u_id} --> {v_id}"
    eps = edge.get("endpoints", [])
    extra = f" (+{len(eps) - 3})" if len(eps) > 3 else ""
    return f'  {u_id} == "{" | ".join(eps[:3]) + extra}" ==> {v_id}'


def emit_mermaid_diagram(sg: RepoSupergraph, seeds: list[str], hops: int = 2) -> str:
    depths, _ = sg.slice_subgraph(seeds, forward_hops=hops, reverse_hops=1)
    nodes = sorted(depths.keys())
    id_map = {p: f"N{idx}" for idx, p in enumerate(nodes)}
    fe_nodes = [p for p in nodes if sg.digraph.nodes[p].get("lang") == "ts"]
    be_nodes = [p for p in nodes if sg.digraph.nodes[p].get("lang") != "ts"]

    lines = ["flowchart LR"]
    lines.extend(_render_mermaid_subgraph("Frontend_Atomic_and_SDK", fe_nodes, id_map, sg))
    lines.extend(_render_mermaid_subgraph("Backend_Clean_Architecture", be_nodes, id_map, sg))
    for u in nodes:
        for v in sg.digraph.successors(u):
            if v in id_map:
                lines.append(_format_mermaid_edge(id_map[u], id_map[v], sg.digraph.edges[u, v]))
    return "\n".join(lines) + "\n"


def emit_hotspots_xml(hotspots: list[HotspotItem], temporal: list[TemporalPair], days: int) -> str:
    out = [f'<supergraph_hotspots window_days="{days}">', f'  <crime_scene_hotspots count="{len(hotspots)}">']
    for h in hotspots:
        out.append(f'    <hotspot path="{escape(h.path)}" role="{h.role}" commits="{h.commits_90d}" max_cc="{h.max_cc}" score="{h.hotspot_score}" lines="{h.lines}"/>')
    out.extend(["  </crime_scene_hotspots>", f'  <temporal_coupling count="{len(temporal)}">'])
    for t in temporal:
        out.append(f'    <co_change file_a="{escape(t.file_a)}" file_b="{escape(t.file_b)}" co_commits="{t.co_commits}" hidden_coupling="{str(not t.has_direct_edge).lower()}"/>')
    out.extend(["  </temporal_coupling>", "</supergraph_hotspots>\n"])
    return "\n".join(out)
