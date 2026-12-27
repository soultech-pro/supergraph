from __future__ import annotations

import ast
import json
import pathlib
import re
import tomllib
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.pkg_dts import (
    extract_ds_dts_signatures,
    find_nm_pkg_dir,
    read_npm_subpath_exports,
)
from supergraph.graph.builder import RepoSupergraph

DTS_EXPORT_SYM_RE = re.compile(r"export\s+(?:declare\s+)?(?:function|const|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
RAW_HTML_SHADOW_MAP = (
    ("button", "<button", "Raw <button> used where package provides Button brick"),
    ("input", "<input", "Raw <input> used where package provides Input brick"),
    ("select", "<select", "Raw <select> used where package provides Select brick"),
)


@dataclass(frozen=True)
class PackageAdoptionReport:
    package: str
    ecosystem: str
    available: list[str]
    used: list[str]
    unused: list[str]
    reinventions: list[str]
    dts_props: dict[str, str]


def _collect_ts_code_tokens(sg: RepoSupergraph) -> set[str]:
    tokens: set[str] = set()
    for tf in sg.ts_files.values():
        tokens.update(tf.calls)
        tokens.update(tf.design_system_pkgs)
        tokens.update(imp.split("/")[-1] for imp in tf.imports_raw)
    return tokens


def _scan_single_ts_shadow(sg: RepoSupergraph, rel_p: str, tf, pkg_name: str, avail_low: set[str]) -> list[str]:
    src = (sg.cfg.root / rel_p).read_text(encoding="utf-8", errors="ignore")
    hits = [f"{rel_p}: {msg}" for k, tag, msg in RAW_HTML_SHADOW_MAP if k in avail_low and tag in src]
    if tf.hardcoded_hex and pkg_name == sg.cfg.design_system_pkg:
        hits.append(f"{rel_p}: {len(tf.hardcoded_hex)} hardcoded #hex color(s) bypass '{pkg_name}' theme tokens")
    return hits


def _detect_ts_reinventions(sg: RepoSupergraph, pkg_name: str, avail: list[str]) -> list[str]:
    avail_low = {a.lower() for a in avail}
    shadows: list[str] = []
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role not in ("FE_Test", "FE_00_Quark", "FE_01_Atom") and pkg_name not in p:
            shadows.extend(_scan_single_ts_shadow(sg, p, tf, pkg_name, avail_low))
    return shadows[:25]


def _introspect_npm_package(sg: RepoSupergraph, pkg_name: str) -> PackageAdoptionReport | None:
    pkg_dir = find_nm_pkg_dir(sg.cfg.root, pkg_name)
    if not pkg_dir:
        return None
    dts_syms = {s.split("/")[-1] for s in read_npm_subpath_exports(sg.cfg.root, pkg_name).get(pkg_name, [])}
    for dts in sorted(pkg_dir.rglob("*.d.ts"))[:35]:
        dts_syms.update(DTS_EXPORT_SYM_RE.findall(dts.read_text(encoding="utf-8", errors="ignore")))
    avail = sorted(s for s in dts_syms if len(s) >= 2 and not s.startswith("_"))
    toks = _collect_ts_code_tokens(sg)
    toks_low = {t.lower() for t in toks}
    used = sorted(s for s in avail if s in toks or s.lower() in toks_low)
    shadows = _detect_ts_reinventions(sg, pkg_name, avail)
    return PackageAdoptionReport(pkg_name, "ts-npm", avail, used, sorted(set(avail) - set(used)), shadows, extract_ds_dts_signatures(sg.cfg.root, pkg_name))


def _find_py_pkg_dir(repo_root: pathlib.Path, pkg_name: str) -> pathlib.Path | None:
    norm = pkg_name.replace("-", "_")
    for cand in (repo_root / norm, repo_root / "src" / norm, *sorted((repo_root / ".venv/lib").glob(f"python*/site-packages/{norm}"))):
        if cand.is_dir():
            return cand
    return None


def _extract_ast_exports_from_file(fp: pathlib.Path) -> set[str]:
    try:
        tree = ast.parse(fp.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            names.add(node.name)
        elif isinstance(node, ast.ImportFrom):
            names.update(n.asname or n.name for n in node.names if n.name != "*" and not (n.asname or n.name).startswith("_"))
    return names


def _extract_py_public_exports(pkg_dir: pathlib.Path) -> list[str]:
    files = [pkg_dir / "__init__.py", *sorted(pkg_dir.glob("*.py"))[:12], *sorted(pkg_dir.glob("*/*.py"))[:16]]
    exports: set[str] = set()
    for fp in files:
        if fp.is_file():
            exports |= _extract_ast_exports_from_file(fp)
    return sorted(exports)


def _collect_repo_py_package_refs(sg: RepoSupergraph, norm_pkg: str) -> set[str]:
    refs: set[str] = set()
    for p, pf in sg.py_files.items():
        src = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")
        if norm_pkg not in src:
            continue
        refs.update(pf.calls)
        refs.update(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", src))
    return refs


def _introspect_py_package(sg: RepoSupergraph, pkg_name: str) -> PackageAdoptionReport | None:
    pkg_dir = _find_py_pkg_dir(sg.cfg.root, pkg_name)
    if not pkg_dir:
        return None
    avail = _extract_py_public_exports(pkg_dir)
    refs = _collect_repo_py_package_refs(sg, pkg_name.replace("-", "_"))
    used = sorted(s for s in avail if s in refs)
    return PackageAdoptionReport(pkg_name, "python", avail, used, sorted(set(avail) - set(used)), [], {})


def _introspect_go_package(sg: RepoSupergraph, pkg_name: str) -> PackageAdoptionReport | None:
    matching = [gf for gf in sg.go_files.values() if gf.package == pkg_name or pkg_name in gf.rel_path]
    if not matching:
        return None
    avail = sorted({s.name.split(".")[-1] for gf in matching for s in gf.symbols if s.exported})
    other_calls = _collect_other_go_calls(sg, set(matching))
    used = sorted(s for s in avail if s in other_calls)
    return PackageAdoptionReport(pkg_name, "go", avail, used, sorted(set(avail) - set(used)), [], {})


def _collect_other_go_calls(sg: RepoSupergraph, excluded: set) -> set[str]:
    calls: set[str] = set()
    for gf in sg.go_files.values():
        if gf not in excluded:
            for sym in gf.symbols:
                calls.update(sym.inner_calls)
    return calls


def _discover_npm_deps(sg: RepoSupergraph) -> list[str]:
    pkgs = [sg.cfg.design_system_pkg] if find_nm_pkg_dir(sg.cfg.root, sg.cfg.design_system_pkg) else []
    for rel in ("apps/web/package.json", "package.json"):
        pj = sg.cfg.root / rel
        if pj.is_file():
            deps = json.loads(pj.read_text(encoding="utf-8")).get("dependencies", {})
            pkgs.extend(k for k in sorted(deps) if find_nm_pkg_dir(sg.cfg.root, k) and k not in pkgs)
    return pkgs


def _discover_pyproject_deps(sg: RepoSupergraph) -> list[str]:
    pyproj = sg.cfg.root / "pyproject.toml"
    if not pyproj.is_file():
        return []
    raw_deps = tomllib.loads(pyproj.read_text(encoding="utf-8")).get("project", {}).get("dependencies", [])
    names = [re.split(r"[><=~;\[\s]", d.strip())[0] for d in raw_deps]
    return [nm for nm in names if nm and _find_py_pkg_dir(sg.cfg.root, nm)]


def _format_package_xml(r: PackageAdoptionReport) -> list[str]:
    pct = round(100.0 * len(r.used) / max(1, len(r.available)), 1)
    out = [
        f'  <package name="{escape(r.package)}" ecosystem="{r.ecosystem}" exported_capabilities="{len(r.available)}" used="{len(r.used)}" utilization_pct="{pct}">',
        f'    <active_capabilities>{escape(", ".join(r.used[:35]))}</active_capabilities>',
        f'    <untapped_capabilities>{escape(", ".join(r.unused[:35]))}</untapped_capabilities>',
    ]
    out.extend(f"    <shadow_reinvention>{escape(sh)}</shadow_reinvention>" for sh in r.reinventions)
    out.extend(f'    <dts_prop_contract name="{escape(k)}">{escape(v)}</dts_prop_contract>' for k, v in r.dts_props.items())
    out.append("  </package>")
    return out


def _introspect_any_package(sg: RepoSupergraph, pkg_name: str) -> PackageAdoptionReport | None:
    for fn in (_introspect_npm_package, _introspect_py_package, _introspect_go_package):
        rep = fn(sg, pkg_name)
        if rep and rep.available:
            return rep
    return None


def _collect_adoption_reports(sg: RepoSupergraph, pkg_query: str | None) -> list[PackageAdoptionReport]:
    auto_mode = (not pkg_query) or (pkg_query == "auto")
    targets = (_discover_npm_deps(sg) + _discover_pyproject_deps(sg))[:6] if auto_mode else [pkg_query]
    reports: list[PackageAdoptionReport] = []
    for t in dict.fromkeys(targets):
        rep = _introspect_any_package(sg, t)
        if rep:
            reports.append(rep)
    return reports


def run_package_adoption(sg: RepoSupergraph, pkg_query: str | None = None) -> tuple[str, list[str]]:
    """Measure capability utilization of Astryx / NPM / Python / Go packages & detect Shadow-Brick reinventions."""
    reports = _collect_adoption_reports(sg, pkg_query)
    tot_shadows = sum(len(r.reinventions) for r in reports)
    out = [f'<supergraph_adoption packages_analyzed="{len(reports)}" shadow_reinventions="{tot_shadows}">']
    for r in reports:
        out.extend(_format_package_xml(r))
    out.append("</supergraph_adoption>\n")
    hi = ", ".join(f"{r.package} ({len(r.used)}/{len(r.available)})" for r in reports[:4]) or "none matched"
    col = "yellow" if tot_shadows else "green"
    return "\n".join(out), [f"Packages: [bold cyan]{hi}[/bold cyan] · Shadow Reinventions: [bold {col}]{tot_shadows}[/bold {col}]"]
