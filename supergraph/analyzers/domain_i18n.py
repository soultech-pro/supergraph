from __future__ import annotations

import json
import pathlib
import re
from collections import Counter
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph

FACADE_FILES = frozenset({"index.ts", "index.tsx", "index.js", "__init__.py", "api.py", "facade.py", "public.ts", "contracts.py"})
SHARED_DOMAINS = frozenset({"global", "common", "shared", "ui", "core"})
LANG_CODE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
GENERIC_I18N_RE = re.compile(r"""(?:\bt|\bi18n\.t|\b_)\(\s*['"]([a-zA-Z0-9_]+(?::|\.)[a-zA-Z0-9_.-]+)['"]""")


def _resolve_domain_membership(rel_path: str, roots: list[str]) -> tuple[str, bool] | None:
    for r in roots:
        pref = r.strip("/") + "/"
        if rel_path.startswith(pref):
            tail = rel_path[len(pref):].split("/")
            if len(tail) >= 2:
                is_facade = (len(tail) == 2 and tail[1] in FACADE_FILES) or tail[-1] in ("facade.py", "public.ts")
                return tail[0], is_facade
    return None


def _top_package_name(rel_path: str) -> str:
    parts = rel_path.split("/")
    return "/".join(parts[:2]) if len(parts) >= 3 else (parts[0] if len(parts) == 2 else "root")


def _scan_boundary_edges(sg: RepoSupergraph) -> tuple[list[tuple[str, str, str, str]], Counter[tuple[str, str]]]:
    violations: list[tuple[str, str, str, str]] = []
    pkg_edges: Counter[tuple[str, str]] = Counter()
    for u, v, data in sg.digraph.edges(data=True):
        if data.get("kind") != "import" or "test" in u.lower():
            continue
        pu, pv = _top_package_name(u), _top_package_name(v)
        if pu != pv:
            pkg_edges[(pu, pv)] += 1
        du = _resolve_domain_membership(u, sg.cfg.domain_roots)
        dv = _resolve_domain_membership(v, sg.cfg.domain_roots)
        if du and dv and du[0] != dv[0] and dv[0] not in SHARED_DOMAINS and not dv[1]:
            violations.append((u, du[0], v, dv[0]))
    return sorted(violations), pkg_edges


def audit_domain_boundaries(sg: RepoSupergraph) -> tuple[str, list[str], int]:
    """Enforce DDD subdomain facade encapsulation & compute package coupling matrix."""
    violations, pkg_edges = _scan_boundary_edges(sg)
    out = [f'<supergraph_boundaries violations="{len(violations)}" cross_package_links="{len(pkg_edges)}">', "  <facade_violations>"]
    for u, dom_u, v, dom_v in violations:
        out.append(f'    <violation from_file="{escape(u)}" from_domain="{escape(dom_u)}" target_private="{escape(v)}" target_domain="{escape(dom_v)}"/>')
    out.extend(["  </facade_violations>", "  <package_coupling_matrix>"])
    for (pu, pv), cnt in pkg_edges.most_common(20):
        out.append(f'    <coupling from_pkg="{escape(pu)}" to_pkg="{escape(pv)}" imports="{cnt}"/>')
    out.extend(["  </package_coupling_matrix>", "</supergraph_boundaries>\n"])
    col = "red" if violations else "green"
    return "\n".join(out), [f"DDD Facade Violations: [bold {col}]{len(violations)}[/bold {col}] · Cross-Package Links: [bold cyan]{len(pkg_edges)}[/bold cyan]"], len(violations)


def _flatten_json(data: object, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    if not isinstance(data, dict):
        return keys
    for k, val in data.items():
        if k == "uiDict" and isinstance(val, dict) and not prefix:
            keys |= _flatten_json(val, "")
            continue
        full = f"{prefix}.{k}" if prefix else str(k)
        keys |= _flatten_json(val, full) if isinstance(val, dict) else {full}
    return keys


def _classify_catalog_file(root: pathlib.Path, json_path: pathlib.Path, domain_roots: list[str]) -> tuple[str, str] | None:
    stem, parent = json_path.stem, json_path.parent.name
    rel = str(json_path.relative_to(root)).replace("\\", "/")
    dom_hit = _resolve_domain_membership(rel, domain_roots)
    if LANG_CODE_RE.match(stem):
        domain = dom_hit[0] if dom_hit else (parent if parent not in ("locales", "i18n", "messages") else "global")
        return domain, stem
    return (stem, parent) if LANG_CODE_RE.match(parent) else None


def _iter_locale_json_paths(sg: RepoSupergraph) -> list[pathlib.Path]:
    found: set[pathlib.Path] = set()
    for d in sg.cfg.i18n_dirs:
        base = sg.cfg.root / d
        if base.is_dir():
            found.update(base.rglob("*.json"))
    for dr in sg.cfg.domain_roots:
        base = sg.cfg.root / dr
        if base.is_dir():
            found.update(p for p in base.rglob("*.json") if any(seg in p.parts for seg in ("locales", "i18n")))
    return sorted(found)


def _load_subdomain_catalogs(sg: RepoSupergraph) -> dict[str, dict[str, set[str]]]:
    catalogs: dict[str, dict[str, set[str]]] = {}
    for jp in _iter_locale_json_paths(sg):
        cls = _classify_catalog_file(sg.cfg.root, jp, sg.cfg.domain_roots)
        if not cls:
            continue
        try:
            flat = _flatten_json(json.loads(jp.read_text(encoding="utf-8")))
        except ValueError:
            continue
        if flat:
            catalogs.setdefault(cls[0], {}).setdefault(cls[1], set()).update(flat)
    return catalogs


def _collect_code_i18n_refs(sg: RepoSupergraph) -> tuple[set[str], set[str], list[tuple[str, str, str]]]:
    static_k, prefixes, domain_usages = set(), set(), []
    for p, tf in sg.ts_files.items():
        dom = _resolve_domain_membership(p, sg.cfg.domain_roots)
        for k, is_pref, _ in tf.i18n_keys:
            (prefixes if is_pref else static_k).add(k)
            if dom and not is_pref:
                domain_usages.append((p, dom[0], k))
        for m in GENERIC_I18N_RE.finditer((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")):
            norm_k = m.group(1).replace(":", ".")
            static_k.add(norm_k)
            if dom:
                domain_usages.append((p, dom[0], norm_k))
    for p in sg.py_files:
        for m in GENERIC_I18N_RE.finditer((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")):
            static_k.add(m.group(1).replace(":", "."))
    return static_k, prefixes, domain_usages


def _compute_parity_gaps(catalogs: dict[str, dict[str, set[str]]]) -> list[tuple[str, str, list[str]]]:
    gaps: list[tuple[str, str, list[str]]] = []
    for dom, by_lang in sorted(catalogs.items()):
        union_keys = set().union(*by_lang.values())
        for lang, l_keys in sorted(by_lang.items()):
            missing = sorted(union_keys - l_keys)
            if missing:
                gaps.append((dom, lang, missing))
    return gaps


def _detect_cross_domain_i18n_leaks(catalogs: dict[str, dict[str, set[str]]], usages: list[tuple[str, str, str]]) -> list[str]:
    key_owners: dict[str, set[str]] = {}
    for dom, by_lang in catalogs.items():
        for k in set().union(*by_lang.values()):
            key_owners.setdefault(k, set()).add(dom)
    leaks: list[str] = []
    for fpath, file_dom, key in usages:
        owners = key_owners.get(key, set())
        if owners and file_dom not in owners and not (owners & SHARED_DOMAINS):
            leaks.append(f"{fpath} (domain={file_dom}) uses '{key}' owned by {','.join(sorted(owners))}")
    return sorted(set(leaks))


def _unused_keys_and_langs(catalogs: dict[str, dict[str, set[str]]], static_k: set[str], prefixes: set[str]) -> tuple[list[str], list[str]]:
    all_keys = {k for by_l in catalogs.values() for ks in by_l.values() for k in ks}
    langs = sorted({lg for by_l in catalogs.values() for lg in by_l})
    if not static_k:
        return [], langs
    dead = sorted(k for k in all_keys if k not in static_k and not any(k.startswith(pref) for pref in prefixes))
    return dead, langs


def audit_subdomain_i18n(sg: RepoSupergraph) -> tuple[str, list[str]]:
    """Audit subdomain locale parity across languages, cross-domain key leaks & unused translation keys."""
    catalogs = _load_subdomain_catalogs(sg)
    static_k, prefixes, usages = _collect_code_i18n_refs(sg)
    gaps = _compute_parity_gaps(catalogs)
    leaks = _detect_cross_domain_i18n_leaks(catalogs, usages)
    dead_keys, langs = _unused_keys_and_langs(catalogs, static_k, prefixes)

    out = [f'<supergraph_i18n domains="{len(catalogs)}" languages="{escape(",".join(langs))}" parity_gaps="{len(gaps)}" domain_leaks="{len(leaks)}" unused_keys="{len(dead_keys)}">']
    out.extend(f'  <missing_locale_keys domain="{escape(d)}" lang="{escape(lg)}" count="{len(m)}" sample="{escape(", ".join(m[:10]))}"/>' for d, lg, m in gaps)
    out.extend(f"  <cross_domain_key_leak>{escape(lk)}</cross_domain_key_leak>" for lk in leaks[:25])
    out.extend(f"  <unused_catalog_key>{escape(dk)}</unused_catalog_key>" for dk in dead_keys[:30])
    out.append("</supergraph_i18n>\n")
    summary = [f"i18n Domains: [bold cyan]{len(catalogs)}[/bold cyan] ({', '.join(langs) or 'no catalogs'}) · Parity Gaps: [bold yellow]{len(gaps)}[/bold yellow] · Domain Leaks: [bold red]{len(leaks)}[/bold red]"]
    return "\n".join(out), summary
