from __future__ import annotations

import networkx as nx
from supergraph.graph.builder import RepoSupergraph


def _build_intra_symbol_graph(syms, key_fn) -> nx.Graph:
    g = nx.Graph()
    by_key = {key_fn(s): s.name for s in syms}
    for s in syms:
        g.add_node(s.name)
        for ref in s.inner_calls:
            tgt = by_key.get(ref)
            if tgt and tgt != s.name:
                g.add_edge(s.name, tgt)
    return g


def compute_split_clusters(sg: RepoSupergraph, rel_path: str) -> list[list[str]]:
    if rel_path in sg.ts_files:
        syms = [s for s in sg.ts_files[rel_path].symbols if s.kind in ("function", "const")]
        g = _build_intra_symbol_graph(syms, lambda s: s.name)
    elif rel_path in sg.py_files:
        syms = [s for s in sg.py_files[rel_path].symbols if not s.is_protocol and s.kind in ("function", "method")]
        g = _build_intra_symbol_graph(syms, lambda s: s.name.split(".")[-1])
    elif rel_path in sg.go_files:
        syms = [s for s in sg.go_files[rel_path].symbols if s.kind in ("func", "method")]
        g = _build_intra_symbol_graph(syms, lambda s: s.name.split(".")[-1])
    else:
        return []
    return sorted((sorted(c) for c in nx.connected_components(g)), key=len, reverse=True)


def _collect_needed_spans(symbols, fn_name: str) -> list[tuple[int, int]]:
    by_key = {s.name.split(".")[-1]: s for s in symbols}
    by_key.update({s.name: s for s in symbols})
    targets = [by_key[k.strip()] for k in fn_name.split(",") if k.strip() in by_key]
    if not targets:
        return []
    seen = {t.name for t in targets}
    queue = list(targets)
    spans: list[tuple[int, int]] = []
    while queue:
        cur = queue.pop()
        spans.append((max(1, cur.lineno - 1), cur.end_lineno))
        for ref in cur.inner_calls:
            cand = by_key.get(ref)
            if cand and cand.name not in seen:
                seen.add(cand.name)
                queue.append(cand)
    return spans


def _merge_line_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1] + 2:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def extract_surgical_function_slice(sg: RepoSupergraph, rel_path: str, fn_name: str) -> str | None:
    syms = sg.py_files[rel_path].symbols if rel_path in sg.py_files else (sg.ts_files[rel_path].symbols if rel_path in sg.ts_files else (sg.go_files[rel_path].symbols if rel_path in sg.go_files else []))
    spans = _collect_needed_spans(syms, fn_name)
    if not spans:
        return None
    full_lines = (sg.cfg.root / rel_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    imp_end = max((idx for idx, ln in enumerate(full_lines[:45], 1) if ln.startswith(("import ", "from "))), default=0)
    if imp_end > 0:
        spans.append((1, imp_end))
    prefix = "#" if rel_path.endswith(".py") else "//"
    chunks = [f"{prefix} --- lines {s}..{e} ---\n" + "\n".join(full_lines[s - 1:e]) for s, e in _merge_line_spans(spans)]
    return "\n\n".join(chunks)
