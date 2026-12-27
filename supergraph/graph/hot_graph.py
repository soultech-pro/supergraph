from __future__ import annotations

import pathlib
import time
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.cache import AstDiskCache
from supergraph.config import SupergraphConfig, iter_repo_files
from supergraph.graph.builder import (
    RepoSupergraph,
    _parse_cached,
    _populate_graph_edges,
    build_repo_supergraph,
)
from supergraph.parsers.contract_linker import link_fe_be_contracts


@dataclass
class HotGraphSession:
    sg: RepoSupergraph
    file_stats: dict[str, tuple[int, int]]
    toml_mtime_ns: int
    ram_hits: int = 0
    incremental_syncs: int = 0
    last_latency_ms: float = 0.0
    last_mode: str = "cold-build"


_HOT_SESSIONS: dict[str, HotGraphSession] = {}


def _toml_mtime(root: pathlib.Path) -> int:
    tp = root / ".supergraph.toml"
    return tp.stat().st_mtime_ns if tp.is_file() else 0


def _scan_repo_stats(cfg: SupergraphConfig) -> tuple[dict[str, pathlib.Path], dict[str, tuple[int, int]]]:
    paths: dict[str, pathlib.Path] = {}
    stats: dict[str, tuple[int, int]] = {}
    for p in iter_repo_files(cfg):
        rel = str(p.relative_to(cfg.root)).replace("\\", "/")
        st = p.stat()
        paths[rel] = p
        stats[rel] = (st.st_mtime_ns, st.st_size)
    return paths, stats


def _diff_file_stats(old_s: dict[str, tuple[int, int]], new_s: dict[str, tuple[int, int]]) -> tuple[list[str], list[str]]:
    changed = [rel for rel, st in new_s.items() if old_s.get(rel) != st]
    removed = [rel for rel in old_s if rel not in new_s]
    return changed, removed


def _apply_incremental_mutation(sg: RepoSupergraph, paths: dict[str, pathlib.Path], changed: list[str], removed: list[str]) -> RepoSupergraph:
    ts_f, py_f, go_f = dict(sg.ts_files), dict(sg.py_files), dict(sg.go_files)
    for rel in removed:
        ts_f.pop(rel, None)
        py_f.pop(rel, None)
        go_f.pop(rel, None)
    cache = AstDiskCache(sg.cfg.root)
    for rel in changed:
        p = paths[rel]
        parsed = _parse_cached(cache, sg.cfg.root, p)
        if p.suffix == ".py":
            py_f[rel] = parsed
        elif p.suffix == ".go":
            go_f[rel] = parsed
        else:
            ts_f[rel] = parsed
    cache.save()
    contracts = link_fe_be_contracts(ts_f, py_f, go_files=go_f, api_barrels=sg.cfg.api_barrels)
    g = _populate_graph_edges(ts_f, py_f, go_f, contracts)
    return RepoSupergraph(cfg=sg.cfg, ts_files=ts_f, py_files=py_f, go_files=go_f, contracts=contracts, digraph=g)


def get_hot_supergraph(root: pathlib.Path) -> tuple[RepoSupergraph, str]:
    """Return in-memory RepoSupergraph with O(changed_files) incremental AST refresh."""
    t0 = time.perf_counter()
    resolved = root.resolve()
    key = str(resolved)
    cur_toml = _toml_mtime(resolved)
    sess = _HOT_SESSIONS.get(key)

    if sess is None or sess.toml_mtime_ns != cur_toml:
        cfg = SupergraphConfig.load(resolved)
        _, stats = _scan_repo_stats(cfg)
        sg = build_repo_supergraph(cfg)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        _HOT_SESSIONS[key] = HotGraphSession(sg=sg, file_stats=stats, toml_mtime_ns=cur_toml, last_latency_ms=ms)
        return sg, "cold-build"

    paths, new_stats = _scan_repo_stats(sess.sg.cfg)
    changed, removed = _diff_file_stats(sess.file_stats, new_stats)
    if not changed and not removed:
        sess.ram_hits += 1
        sess.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        sess.last_mode = "hot-ram-hit"
        return sess.sg, sess.last_mode

    sess.sg = _apply_incremental_mutation(sess.sg, paths, changed, removed)
    sess.file_stats = new_stats
    sess.incremental_syncs += 1
    sess.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    sess.last_mode = f"incremental(+{len(changed)}/-{len(removed)})"
    return sess.sg, sess.last_mode


def emit_hot_status_xml(root: pathlib.Path) -> str:
    sg, mode = get_hot_supergraph(root)
    sess = _HOT_SESSIONS[str(root.resolve())]
    return (
        f'<supergraph_hot_cache root="{escape(str(sg.cfg.root))}" mode="{escape(mode)}" '
        f'latency_ms="{sess.last_latency_ms}" tracked_files="{len(sess.file_stats)}" '
        f'edges="{sg.digraph.number_of_edges()}" ram_hits="{sess.ram_hits}" '
        f'incremental_syncs="{sess.incremental_syncs}"/>\n'
    )
