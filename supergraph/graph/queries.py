from __future__ import annotations

import pathlib
from typing import Any
import networkx as nx

BARREL_FILES = frozenset({
    "apps/web/src/sdk/tarotApi.ts",
    "apps/web/src/sdk/types.ts",
    "apps/web/src/design-system/00-quarks/Q09_UiLocaleDict.ts",
})
SKIP_DEAD_ROLES = frozenset({"FE_Test", "FE_05_Screen"})
SKIP_DEAD_SUFFIXES = ("main.tsx", "App.tsx", "vite.config.ts")


def is_barrel(path: str) -> bool:
    return any(path.endswith(b) for b in BARREL_FILES)


def is_test_path(p: str) -> bool:
    low = p.lower()
    return "__tests__" in low or "/tests/" in low or ".test." in low or pathlib.Path(p).name.startswith("test_")


def resolve_targets(sg: Any, query: str) -> list[str]:
    q_norm = query.strip().replace("\\", "/")
    if q_norm in sg.digraph:
        return [q_norm]
    all_paths = sorted(sg.digraph.nodes())
    hits = [p for p in all_paths if q_norm.lower() in pathlib.Path(p).name.lower() or p.endswith(q_norm)]
    if hits and "test" not in q_norm.lower():
        non_tests = [p for p in hits if not is_test_path(p)]
        if non_tests:
            hits = non_tests
    return hits if hits else _match_symbol_owners(sg, q_norm)


def _match_symbol_owners(sg: Any, q_norm: str) -> list[str]:
    hits = [p for p, tf in sg.ts_files.items() if any(s.name == q_norm for s in tf.symbols)]
    for p, pf in sg.py_files.items():
        if q_norm in pf.db_tables or any(s.name == q_norm or s.name.endswith(f".{q_norm}") for s in pf.symbols):
            hits.append(p)
    hits.extend(p for p, gf in sg.go_files.items() if any(s.name == q_norm for s in gf.symbols))
    return sorted(set(hits))


def _bfs_forward_fe(sg: Any, seeds: list[str], hops: int, depths: dict[str, int]) -> None:
    g = sg.digraph
    frontier = list(seeds)
    for hop in range(1, hops + 1):
        nxt: list[str] = []
        for u in frontier:
            if sg.cfg.is_barrel_path(u):
                continue
            for v in g.successors(u):
                if g.edges[u, v].get("kind") == "rest" and sg.cfg.is_api_barrel_path(u):
                    continue
                if v not in depths:
                    depths[v] = hop
                    if not sg.cfg.is_barrel_path(v):
                        nxt.append(v)
        frontier = nxt


def _bridge_to_backend(sg: Any, used_sdk: set[str], hops: int, depths: dict[str, int]) -> None:
    be_frontier: list[str] = []
    for link in sg.contracts:
        if link.fe_fn in used_sdk and link.be_file:
            depths.setdefault(link.be_file, 1)
            be_frontier.append(link.be_file)
    for hop in range(2, hops + 2):
        nxt = [v for u in be_frontier for v in sg.digraph.successors(u) if v not in depths]
        for v in nxt:
            depths[v] = hop
        be_frontier = nxt


def _bfs_reverse(g: nx.DiGraph, seeds: list[str], rev_hops: int, depths: dict[str, int]) -> None:
    frontier = list(seeds)
    for r_hop in range(1, rev_hops + 1):
        nxt = [pred for u in frontier for pred in g.predecessors(u) if pred not in depths]
        for pred in nxt:
            depths[pred] = r_hop
        frontier = nxt


def compute_slice(sg: Any, seeds: list[str], forward_hops: int, reverse_hops: int) -> tuple[dict[str, int], set[str]]:
    depths: dict[str, int] = {s: 0 for s in seeds}
    _bfs_forward_fe(sg, seeds, forward_hops, depths)
    used_sdk = {
        nm for u in depths if u in sg.ts_files
        for dep, names in sg.ts_files[u].named_imports.items() if sg.cfg.is_api_barrel_path(dep)
        for nm in names
    }
    if used_sdk:
        _bridge_to_backend(sg, used_sdk, forward_hops, depths)
    _bfs_reverse(sg.digraph, seeds, reverse_hops, depths)
    return depths, used_sdk


def _trace_ts_symbol(ts_files: dict, name: str, defs: list[str], imps: list[str], calls: list[str], envs: list[str]) -> None:
    for p, tf in ts_files.items():
        defs.extend(f"{p}:{s.lineno} ({s.kind}, cc={s.complexity})" for s in tf.symbols if s.name == name)
        imps.extend(f"{p} <- {dep}" for dep, names in tf.named_imports.items() if name in names)
        if name in tf.calls:
            calls.append(p)
        envs.extend(f"{p}:{ln}" for ev, ln in tf.env_vars if ev == name)


def _trace_py_symbol(py_files: dict, name: str, defs: list[str], calls: list[str], envs: list[str], dbs: list[str]) -> None:
    for p, pf in py_files.items():
        defs.extend(f"{p}:{s.lineno} ({s.signature}, cc={s.complexity})" for s in pf.symbols if name in (s.name, s.name.split(".")[-1]))
        if name in pf.calls:
            calls.append(p)
        envs.extend(f"{p}:{ln} (default={dflt})" for ev, dflt, ln in pf.env_vars if ev == name)
        if name in pf.db_tables:
            dbs.append(p)


def trace_symbol_across_stack(sg: Any, name: str) -> dict[str, list[str]]:
    defs, imps, calls, envs, dbs = [], [], [], [], []
    _trace_ts_symbol(sg.ts_files, name, defs, imps, calls, envs)
    _trace_py_symbol(sg.py_files, name, defs, calls, envs, dbs)
    rests = [
        f"{c.fe_fn} [{c.method} {c.fe_endpoint}] -> {c.be_file}:{c.be_handler}"
        for c in sg.contracts if name in (c.fe_fn, c.be_handler) or name in c.fe_endpoint
    ]
    return {"definitions": sorted(defs), "imports": sorted(imps), "call_sites": sorted(set(calls)), "env_usages": sorted(envs), "rest_contracts": sorted(rests), "db_models": sorted(dbs)}


def _collect_lazy_ts_deps(sg: Any) -> set[str]:
    lazy_deps: set[str] = set()
    for p, tf in sg.ts_files.items():
        if "lazy(" in (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"):
            lazy_deps.update(dep for dep in tf.resolved_deps if dep not in tf.named_imports)
    return lazy_deps


def _find_unused_in_tf(p: str, tf, used_names: set[str]) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    for s in tf.symbols:
        if s.exported and s.kind != "type" and s.name not in used_names:
            out.append((p, s.name, s.lineno))
    return out


def detect_dead_ts_exports(sg: Any) -> list[tuple[str, str, int]]:
    imported = {nm for tf in sg.ts_files.values() for names in tf.named_imports.values() for nm in names}
    called = {c for tf in sg.ts_files.values() for c in tf.calls}
    used_names = imported | called
    lazy_deps = _collect_lazy_ts_deps(sg)
    dead: list[tuple[str, str, int]] = []
    for p, tf in sg.ts_files.items():
        if tf.role not in SKIP_DEAD_ROLES and p not in lazy_deps and not p.endswith(SKIP_DEAD_SUFFIXES):
            dead.extend(_find_unused_in_tf(p, tf, used_names))
    return sorted(dead)
