from __future__ import annotations

import pathlib
import subprocess
import tempfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph
from supergraph.parsers.go_parser import parse_go_file
from supergraph.parsers.py_parser import PyFileInfo, parse_python_file
from supergraph.parsers.ts_parser import parse_ts_file

_RISK_COLORS = {"BREAKING_RISK": "red", "CAUTION": "yellow", "SAFE": "green"}
_TRACKED_EXTS = frozenset({".py", ".ts", ".tsx", ".go"})


@dataclass
class SemanticReviewReport:
    base_ref: str
    changed_files: list[str] = field(default_factory=list)
    breaking_changes: list[str] = field(default_factory=list)
    signature_shifts: list[str] = field(default_factory=list)
    quality_deltas: list[str] = field(default_factory=list)


def _git_diff_names(root: pathlib.Path, *git_args: str) -> list[str]:
    res = subprocess.run(["git", "diff", "--name-only", *git_args], cwd=root, capture_output=True, text=True)
    return sorted({ln.strip() for ln in res.stdout.splitlines() if ln.strip()})


def _select_base_ref(root: pathlib.Path, requested: str) -> tuple[str, list[str]]:
    if requested != "auto":
        return requested, _git_diff_names(root, requested)
    d_files = _git_diff_names(root, "HEAD")
    if d_files:
        return "HEAD", d_files
    p_files = _git_diff_names(root, "HEAD~1..HEAD")
    return ("HEAD~1", p_files) if p_files else ("HEAD", [])


def _parse_historical_unit(root: pathlib.Path, base_ref: str, rel_path: str):
    blob = subprocess.run(["git", "show", f"{base_ref}:{rel_path}"], cwd=root, capture_output=True)
    if blob.returncode != 0:
        return None
    suffix = pathlib.Path(rel_path).suffix
    with tempfile.TemporaryDirectory() as tmp_d:
        tmp_root = pathlib.Path(tmp_d)
        tmp_file = tmp_root / rel_path
        tmp_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file.write_bytes(blob.stdout)
        if suffix == ".py":
            return parse_python_file(tmp_root, tmp_file)
        if suffix == ".go":
            return parse_go_file(tmp_root, tmp_file)
        return parse_ts_file(tmp_root, tmp_file)


def _is_public_sym(sym) -> bool:
    if hasattr(sym, "exported"):
        return bool(sym.exported)
    return not sym.name.split(".")[-1].startswith("_")


def _check_modified_sym(rel_p: str, o_sym, n_sym, rep: SemanticReviewReport) -> None:
    if getattr(o_sym, "params_count", 0) != getattr(n_sym, "params_count", 0) and _is_public_sym(o_sym):
        rep.signature_shifts.append(f"PARAM_ARITY_SHIFT: {rel_p}::{o_sym.name} ({o_sym.params_count} -> {n_sym.params_count} params)")
    if getattr(n_sym, "complexity", 1) - getattr(o_sym, "complexity", 1) >= 3:
        rep.quality_deltas.append(f"COMPLEXITY_SPIKE: {rel_p}::{o_sym.name} (CC {o_sym.complexity} -> {n_sym.complexity})")


def _compare_unit_symbols(rel_p: str, old_syms: list, new_syms: list, rep: SemanticReviewReport) -> None:
    old_map = {s.name: s for s in old_syms}
    new_map = {s.name: s for s in new_syms}
    for name, o_sym in sorted(old_map.items()):
        if name not in new_map and _is_public_sym(o_sym):
            rep.breaking_changes.append(f"REMOVED_PUBLIC_SYMBOL: {rel_p}::{name}")
        elif name in new_map:
            _check_modified_sym(rel_p, o_sym, new_map[name], rep)


def _compare_py_contracts(rel_p: str, old_pf: PyFileInfo, new_pf: PyFileInfo, rep: SemanticReviewReport) -> None:
    for model_nm, old_fields in sorted(old_pf.pydantic_models.items()):
        if model_nm not in new_pf.pydantic_models:
            rep.breaking_changes.append(f"REMOVED_DTO_MODEL: {rel_p}::{model_nm}")
            continue
        dropped = sorted(set(old_fields) - set(new_pf.pydantic_models[model_nm]))
        if dropped:
            rep.breaking_changes.append(f"REMOVED_DTO_FIELDS: {rel_p}::{model_nm} dropped {', '.join(dropped)}")
    old_routes = {(r.method, r.path) for r in old_pf.routes}
    new_routes = {(r.method, r.path) for r in new_pf.routes}
    for method, path in sorted(old_routes - new_routes):
        rep.breaking_changes.append(f"REMOVED_API_ROUTE: {method} {path} ({rel_p})")


def _compare_single_file(sg: RepoSupergraph, rel_p: str, rep: SemanticReviewReport) -> None:
    cur_unit = sg.py_files.get(rel_p) or sg.ts_files.get(rel_p) or sg.go_files.get(rel_p)
    old_unit = _parse_historical_unit(sg.cfg.root, rep.base_ref, rel_p)
    if old_unit is None:
        return
    if cur_unit is None:
        rep.breaking_changes.append(f"DELETED_MODULE: {rel_p}")
        return
    _compare_unit_symbols(rel_p, old_unit.symbols, cur_unit.symbols, rep)
    if isinstance(old_unit, PyFileInfo) and isinstance(cur_unit, PyFileInfo):
        _compare_py_contracts(rel_p, old_unit, cur_unit, rep)


def _filter_review_targets(sg: RepoSupergraph, raw_files: list[str]) -> list[str]:
    return [f for f in raw_files if f in sg.digraph or pathlib.Path(f).suffix in _TRACKED_EXTS]


def _classify_review_risk(rep: SemanticReviewReport) -> str:
    if rep.breaking_changes:
        return "BREAKING_RISK"
    return "CAUTION" if (rep.signature_shifts or rep.quality_deltas) else "SAFE"


def _format_review_xml(rep: SemanticReviewReport, risk: str, screens: list[str], tests: list[str]) -> str:
    out = [f'<supergraph_review base_ref="{escape(rep.base_ref)}" risk="{risk}" changed_files="{len(rep.changed_files)}" breaking="{len(rep.breaking_changes)}" signature_shifts="{len(rep.signature_shifts)}" impacted_tests="{len(tests)}">']
    out.extend(f"  <breaking_change>{escape(b)}</breaking_change>" for b in rep.breaking_changes)
    out.extend(f"  <signature_shift>{escape(s)}</signature_shift>" for s in rep.signature_shifts)
    out.extend(f"  <quality_delta>{escape(q)}</quality_delta>" for q in rep.quality_deltas)
    out.extend(f'  <impacted_screen path="{escape(sc)}"/>' for sc in screens[:15])
    out.extend(f'  <test_to_run path="{escape(tp)}"/>' for tp in tests[:15])
    out.append("</supergraph_review>\n")
    return "\n".join(out)


def build_semantic_review_xml(sg: RepoSupergraph, base_ref: str = "auto") -> tuple[str, list[str]]:
    """Google-Critique style AST Semantic Diff: Breaking symbols/DTOs/routes, CC spikes & UI/Test blast radius."""
    eff_ref, raw_files = _select_base_ref(sg.cfg.root, base_ref)
    tracked = _filter_review_targets(sg, raw_files)
    rep = SemanticReviewReport(base_ref=eff_ref, changed_files=tracked)
    for rel_p in tracked:
        _compare_single_file(sg, rel_p, rep)

    live_seeds = [f for f in tracked if f in sg.digraph]
    callers = sg.blast_radius(live_seeds) if live_seeds else []
    screens = [p for p, _ in callers if sg.digraph.nodes[p].get("role", "").startswith("FE_05")]
    tests = sg.impacted_tests(live_seeds) if live_seeds else []
    risk = _classify_review_risk(rep)
    col = _RISK_COLORS[risk]
    summary = [f"Base: [bold cyan]{eff_ref}[/bold cyan] · Risk: [bold {col}]{risk}[/bold {col}] · Changed: [bold]{len(tracked)}[/bold] · Breaking: [bold]{len(rep.breaking_changes)}[/bold] · Shifts: [bold]{len(rep.signature_shifts)}[/bold]"]
    return _format_review_xml(rep, risk, screens, tests), summary
