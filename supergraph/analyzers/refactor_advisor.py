from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
import networkx as nx

from supergraph.graph.builder import RepoSupergraph

PRIMITIVE_TAGS = ("HStack", "VStack", "Stack", "Card", "Button", "Text")


@dataclass
class PropDiagnosis:
    name: str
    type_str: str
    optional: bool
    is_callback: bool
    reads: int
    status: str
    forwarded_to: list[str] = field(default_factory=list)


@dataclass
class ExtractionSuggestion:
    kind: str
    title: str
    rationale: str
    members: list[str] = field(default_factory=list)


@dataclass
class FileRefactorBlueprint:
    path: str
    role: str
    lines: int
    maintainability_index: float
    ca: int
    ce: int
    instability: float
    props_name: str | None = None
    props_matrix: list[PropDiagnosis] = field(default_factory=list)
    suggestions: list[ExtractionSuggestion] = field(default_factory=list)


def _classify_prop_status(reads: int, children: list[str]) -> str:
    if reads == 0:
        return "UNUSED"
    if children and reads <= len(children):
        return "DRILLED_ONLY"
    return "LOCAL_AND_DRILLED" if children else "LOCAL"


def _suggest_prop_groups(p_iface, by_child: dict[str, list[str]], out: list[ExtractionSuggestion]) -> None:
    if len(p_iface.fields) < 12:
        return
    for ch, p_list in sorted(by_child.items(), key=lambda x: len(x[1]), reverse=True):
        if len(p_list) >= 4 and not ch.startswith(PRIMITIVE_TAGS):
            out.append(ExtractionSuggestion("GROUP_PROPS_DTO", f"Group {len(p_list)} props forwarded to <{ch}> into a typed sub-DTO", f"Shrinks {p_iface.name} surface & eliminates prop-drilling.", p_list))
    cbs = [f.name for f in p_iface.fields if f.is_callback]
    if len(cbs) >= 5:
        out.append(ExtractionSuggestion("GROUP_PROPS_DTO", f"Bundle {len(cbs)} callbacks into typed actions object", "Separates event handlers from data props.", cbs))


def _analyze_ts_props(tf, bp: FileRefactorBlueprint) -> None:
    if not tf.props_interfaces:
        return
    p_iface = tf.props_interfaces[0]
    bp.props_name = p_iface.name
    by_child: dict[str, list[str]] = {}
    for f in p_iface.fields:
        reads = tf.prop_read_counts.get(f.name, 0)
        children = [ch for ch, p_list in tf.jsx_child_prop_forwards.items() if f.name in p_list]
        for ch in children:
            by_child.setdefault(ch, []).append(f.name)
        bp.props_matrix.append(PropDiagnosis(name=f.name, type_str=f.type_str, optional=f.optional, is_callback=f.is_callback, reads=reads, status=_classify_prop_status(reads, children), forwarded_to=children))
    _suggest_prop_groups(p_iface, by_child, bp.suggestions)


def _suggest_jsx_branches(tf, out: list[ExtractionSuggestion]) -> None:
    seen: set[tuple[int, int]] = set()
    for br in sorted(tf.jsx_extract_branches, key=lambda b: b.lines, reverse=True):
        key = (br.lineno, br.end_lineno)
        if key not in seen:
            seen.add(key)
            out.append(ExtractionSuggestion("EXTRACT_JSX_COMPONENT", f"Extract JSX block L{br.lineno}..L{br.end_lineno} ({br.lines}L, <{br.root_tag}>) into Molecule", f"Self-contained view branch capturing {len(br.captured_props)} props.", br.captured_props))


def _build_hook_affinity_graph(sym) -> nx.Graph:
    aff = nx.Graph()
    sv_set = set(sym.state_vars)
    for fn_name, l0, l1, refs in sym.sub_functions:
        aff.add_node(f"fn:{fn_name}", label=f"{fn_name}(L{l0}-{l1})")
        for r in refs:
            if r in sv_set:
                aff.add_node(f"state:{r}", label=r)
                aff.add_edge(f"fn:{fn_name}", f"state:{r}")
    return aff


def _suggest_single_hook_clusters(sym, out: list[ExtractionSuggestion]) -> None:
    aff = _build_hook_affinity_graph(sym)
    for comp in nx.connected_components(aff):
        fns = sorted(aff.nodes[n]["label"] for n in comp if n.startswith("fn:"))
        sts = sorted(aff.nodes[n]["label"] for n in comp if n.startswith("state:"))
        if fns and sts:
            out.append(ExtractionSuggestion("EXTRACT_HOOK_OR_CLASS", f"Extract cohesive state unit ({len(sts)} state/ref + {len(fns)} fn) from '{sym.name}'", "Exclusive state/ref cluster -> custom hook or service class.", [f"state:{s}" for s in sts] + fns))
        elif len(fns) == 1 and not sts:
            out.append(ExtractionSuggestion("STATIC_HELPER", f"Move stateless helper {fns[0]} out of '{sym.name}' to pure SDK module", "Touches 0 React state/refs.", fns))


def _analyze_ts_jsx_and_hooks(tf, bp: FileRefactorBlueprint) -> None:
    _suggest_jsx_branches(tf, bp.suggestions)
    for sym in tf.symbols:
        if len(sym.state_vars) >= 4 or len(sym.sub_functions) >= 3:
            _suggest_single_hook_clusters(sym, bp.suggestions)


def _suggest_py_param_clumps(concrete: list, out: list[ExtractionSuggestion]) -> None:
    clumps = Counter(tuple(sorted(s.param_names[:5])) for s in concrete if len(s.param_names) >= 3)
    for p_tup, cnt in clumps.items():
        if cnt >= 2:
            out.append(ExtractionSuggestion("EXTRACT_PARAM_DTO", f"Extract `@dataclass(frozen=True)` DTO for repeated parameter clump ({cnt} fns)", "Eliminates repeated parameter lists.", list(p_tup)))


def _build_class_field_graph(m_list: list) -> nx.Graph:
    fg = nx.Graph()
    for m in m_list:
        short = m.name.split(".")[-1]
        if short == "__init__":
            continue
        for sf in m.self_fields:
            if not sf.startswith("__"):
                fg.add_edge(f"m:{short}", f"f:self.{sf}")
    return fg


def _suggest_single_py_class(cls_name: str, m_list: list, out: list[ExtractionSuggestion]) -> None:
    stateless = [m.name.split(".")[-1] for m in m_list if not m.uses_self and not m.name.endswith("__init__")]
    if stateless:
        out.append(ExtractionSuggestion("STATIC_HELPER", f"Move {len(stateless)} stateless method(s) out of `{cls_name}`", "Methods do not access `self`.", stateless))
    comps = list(nx.connected_components(_build_class_field_graph(m_list)))
    if len(comps) < 2:
        return
    for idx, comp in enumerate(comps, 1):
        ms = sorted(n[2:] for n in comp if n.startswith("m:"))
        fs = sorted(n[2:] for n in comp if n.startswith("f:"))
        out.append(ExtractionSuggestion("EXTRACT_PY_SERVICE_CLASS", f"`{cls_name}` cluster #{idx} ({len(ms)} methods on {', '.join(fs[:4])})", "Disjoint field usage (LCOM4 > 1).", fs + ms))


def _analyze_py_classes_and_clumps(pf, bp: FileRefactorBlueprint) -> None:
    concrete = [s for s in pf.symbols if not s.is_protocol and s.kind in ("function", "method")]
    _suggest_py_param_clumps(concrete, bp.suggestions)
    by_cls: dict[str, list] = {}
    for s in concrete:
        if s.kind == "method":
            by_cls.setdefault(s.name.split(".")[0], []).append(s)
    for cls_name, m_list in by_cls.items():
        _suggest_single_py_class(cls_name, m_list, bp.suggestions)


def _estimate_polyglot_mi(lines: int, symbols: list) -> float:
    loc = max(1, lines)
    avg_cc = (sum(getattr(s, "complexity", 1) for s in symbols) / len(symbols)) if symbols else 1.0
    raw = 100.0 - 11.5 * math.log(loc) - 1.8 * avg_cc
    return round(max(5.0, min(100.0, raw)), 1)


def _build_go_field_graph(m_list: list) -> nx.Graph:
    fg = nx.Graph()
    known_m = {m.name.split(".")[-1] for m in m_list}
    for m in m_list:
        m_short = m.name.split(".")[-1]
        for tok in getattr(m, "inner_calls", []):
            if tok not in known_m and tok[:1].islower():
                fg.add_edge(f"m:{m_short}", f"f:{tok}")
    return fg


def _emit_go_clusters(recv: str, fg: nx.Graph, out: list[ExtractionSuggestion]) -> None:
    comps = list(nx.connected_components(fg))
    if len(comps) < 2:
        return
    for idx, comp in enumerate(comps, 1):
        ms = sorted(n[2:] for n in comp if n.startswith("m:"))
        if ms:
            out.append(ExtractionSuggestion("SPLIT_GO_STRUCT", f"Go struct `{recv}` LCOM4 cluster #{idx} ({len(ms)} methods)", "Disjoint receiver field access.", ms))


def _analyze_go_structs(gf, bp: FileRefactorBlueprint) -> None:
    by_recv: dict[str, list] = {}
    for s in gf.symbols:
        if getattr(s, "receiver", ""):
            by_recv.setdefault(s.receiver, []).append(s)
    for recv, m_list in by_recv.items():
        if len(m_list) >= 4:
            _emit_go_clusters(recv, _build_go_field_graph(m_list), bp.suggestions)


def build_file_refactor_blueprint(sg: RepoSupergraph, rel_path: str) -> FileRefactorBlueprint:
    ca, ce, instab = sg.martin_metrics(rel_path)
    if rel_path in sg.ts_files:
        tf = sg.ts_files[rel_path]
        bp = FileRefactorBlueprint(path=rel_path, role=tf.role, lines=tf.lines, maintainability_index=_estimate_polyglot_mi(tf.lines, tf.symbols), ca=ca, ce=ce, instability=instab)
        _analyze_ts_props(tf, bp)
        _analyze_ts_jsx_and_hooks(tf, bp)
        return bp
    if rel_path in sg.go_files:
        gf = sg.go_files[rel_path]
        bp_go = FileRefactorBlueprint(path=rel_path, role=gf.role, lines=gf.lines, maintainability_index=_estimate_polyglot_mi(gf.lines, gf.symbols), ca=ca, ce=ce, instability=instab)
        _analyze_go_structs(gf, bp_go)
        return bp_go
    pf = sg.py_files[rel_path]
    bp_py = FileRefactorBlueprint(path=rel_path, role=pf.role, lines=pf.lines, maintainability_index=pf.maintainability_index, ca=ca, ce=ce, instability=instab)
    _analyze_py_classes_and_clumps(pf, bp_py)
    return bp_py
