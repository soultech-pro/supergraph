from __future__ import annotations

import pathlib
from dataclasses import dataclass
import networkx as nx

from supergraph.cache import AstDiskCache
from supergraph.config import SupergraphConfig, iter_repo_files
from supergraph.graph.queries import (
    BARREL_FILES,
    compute_slice,
    detect_dead_ts_exports,
    resolve_targets,
    trace_symbol_across_stack,
)
from supergraph.parsers.contract_linker import RestContractLink, link_fe_be_contracts
from supergraph.parsers.go_parser import GoFileInfo, parse_go_file
from supergraph.parsers.py_parser import PyFileInfo, parse_python_file
from supergraph.parsers.ts_parser import TsFileInfo, parse_ts_file

__all__ = ["BARREL_FILES", "RepoSupergraph", "build_repo_supergraph", "pure_python_pagerank"]


def pure_python_pagerank(g: nx.DiGraph, alpha: float = 0.85, max_iter: int = 35) -> dict[str, float]:
    nodes = list(g.nodes())
    n = len(nodes)
    if n == 0:
        return {}
    ranks = {u: 1.0 / n for u in nodes}
    for _ in range(max_iter):
        nxt = {u: (1.0 - alpha) / n for u in nodes}
        dangling = sum(ranks[u] for u in nodes if g.out_degree(u) == 0)
        for u in nodes:
            nxt[u] += alpha * dangling / n
            out_d = g.out_degree(u)
            if out_d > 0:
                share = alpha * ranks[u] / out_d
                for v in g.successors(u):
                    nxt[v] += share
        ranks = nxt
    return ranks


@dataclass
class RepoSupergraph:
    cfg: SupergraphConfig
    ts_files: dict[str, TsFileInfo]
    py_files: dict[str, PyFileInfo]
    go_files: dict[str, GoFileInfo]
    contracts: list[RestContractLink]
    digraph: nx.DiGraph

    def unit_skeleton(self, path: str) -> str:
        if path in self.ts_files:
            return self.ts_files[path].skeleton
        if path in self.py_files:
            return self.py_files[path].skeleton
        return self.go_files[path].skeleton if path in self.go_files else ""

    def unit_symbols(self, path: str) -> list:
        if path in self.ts_files:
            return self.ts_files[path].symbols
        if path in self.py_files:
            return self.py_files[path].symbols
        return self.go_files[path].symbols if path in self.go_files else []

    def resolve_query_targets(self, query: str) -> list[str]:
        return resolve_targets(self, query)

    def slice_subgraph(self, seeds: list[str], forward_hops: int = 3, reverse_hops: int = 1) -> tuple[dict[str, int], set[str]]:
        return compute_slice(self, seeds, forward_hops, reverse_hops)

    def blast_radius(self, seeds: list[str]) -> list[tuple[str, int]]:
        seen: dict[str, int] = {s: 0 for s in seeds}
        frontier = list(seeds)
        hop = 0
        while frontier:
            hop += 1
            nxt = [pred for u in frontier for pred in self.digraph.predecessors(u) if pred not in seen]
            for pred in nxt:
                seen[pred] = hop
            frontier = list(dict.fromkeys(nxt))
        return sorted(((k, v) for k, v in seen.items() if v > 0), key=lambda x: (x[1], x[0]))

    def impacted_tests(self, seeds: list[str], extra_nodes: list[str] | None = None) -> list[str]:
        probe = list(dict.fromkeys(seeds + (extra_nodes or [])))
        all_nodes = probe + [p for p, _ in self.blast_radius(probe)]
        return sorted({p for p in all_nodes if "test" in p.lower() or "__tests__" in p})

    def martin_metrics(self, path: str) -> tuple[int, int, float]:
        ca, ce = self.digraph.in_degree(path), self.digraph.out_degree(path)
        return ca, ce, (round(ce / (ca + ce), 2) if (ca + ce) > 0 else 0.0)

    def trace_symbol(self, name: str) -> dict[str, list[str]]:
        return trace_symbol_across_stack(self, name)

    def find_dead_ts_exports(self) -> list[tuple[str, str, int]]:
        return detect_dead_ts_exports(self)

    def find_cycles(self) -> list[list[str]]:
        cycles: list[list[str]] = []
        for scc in nx.strongly_connected_components(self.digraph):
            if len(scc) > 1:
                for cyc in nx.simple_cycles(self.digraph.subgraph(scc)):
                    cycles.append(cyc)
                    if len(cycles) >= 25:
                        return cycles
        return cycles


def _parse_cached(cache: AstDiskCache, root: pathlib.Path, p: pathlib.Path):
    rel = str(p.relative_to(root)).replace("\\", "/")
    st = p.stat()
    hit = cache.get(rel, st.st_mtime_ns, st.st_size)
    if hit is not None:
        return hit
    fn = parse_python_file if p.suffix == ".py" else (parse_go_file if p.suffix == ".go" else parse_ts_file)
    parsed = fn(root, p)
    cache.put(rel, st.st_mtime_ns, st.st_size, parsed)
    return parsed


def _populate_graph_edges(ts_f: dict[str, TsFileInfo], py_f: dict[str, PyFileInfo], go_f: dict[str, GoFileInfo], contracts: list[RestContractLink]) -> nx.DiGraph:
    g = nx.DiGraph()
    for lang, mapping in (("ts", ts_f), ("py", py_f), ("go", go_f)):
        for path, info in mapping.items():
            g.add_node(path, lang=lang, role=info.role, lines=info.lines)
            for dep in info.resolved_deps:
                g.add_edge(path, dep, kind="import")
    for c in contracts:
        if not c.be_file:
            continue
        label = f"{c.method} {c.fe_endpoint}"
        if g.has_edge(c.fe_file, c.be_file) and g.edges[c.fe_file, c.be_file].get("kind") == "rest":
            eps: list[str] = g.edges[c.fe_file, c.be_file]["endpoints"]
            if label not in eps:
                eps.append(label)
        else:
            g.add_edge(c.fe_file, c.be_file, kind="rest", endpoints=[label])
    return g


def build_repo_supergraph(cfg: SupergraphConfig) -> RepoSupergraph:
    ts_files: dict[str, TsFileInfo] = {}
    py_files: dict[str, PyFileInfo] = {}
    go_files: dict[str, GoFileInfo] = {}
    cache = AstDiskCache(cfg.root)
    for p in iter_repo_files(cfg):
        item = _parse_cached(cache, cfg.root, p)
        if p.suffix == ".py":
            py_files[item.rel_path] = item
        elif p.suffix == ".go":
            go_files[item.rel_path] = item
        else:
            ts_files[item.rel_path] = item
    cache.save()
    contracts = link_fe_be_contracts(ts_files, py_files, go_files=go_files, api_barrels=cfg.api_barrels)
    g = _populate_graph_edges(ts_files, py_files, go_files, contracts)
    return RepoSupergraph(cfg=cfg, ts_files=ts_files, py_files=py_files, go_files=go_files, contracts=contracts, digraph=g)
