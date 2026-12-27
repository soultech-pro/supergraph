from __future__ import annotations

import json
import pathlib
from collections import defaultdict
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.domain_i18n import (
    GENERIC_I18N_RE,
    _classify_catalog_file,
    _flatten_json,
    _iter_locale_json_paths,
)
from supergraph.graph.builder import RepoSupergraph


def _collect_key_render_locations(sg: RepoSupergraph) -> dict[str, list[str]]:
    usage_map: dict[str, list[str]] = defaultdict(list)
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role == "FE_Test":
            continue
        for k, is_pref, ln in tf.i18n_keys:
            usage_map[f"{k}*" if is_pref else k].append(f"{p}:{ln}[{tf.role}]")
        for m in GENERIC_I18N_RE.finditer((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")):
            usage_map[m.group(1).replace(":", ".")].append(f"{p}[{tf.role}]")
    for p, pf in sorted(sg.py_files.items()):
        if pf.role != "BE_Test":
            for m in GENERIC_I18N_RE.finditer((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")):
                usage_map[m.group(1).replace(":", ".")].append(f"{p}[{pf.role}]")
    return {k: sorted(set(v)) for k, v in sorted(usage_map.items())}


def build_i18n_map_xml(sg: RepoSupergraph) -> tuple[str, list[str]]:
    usage_map = _collect_key_render_locations(sg)
    out = [f'<supergraph_i18n_map tracked_keys="{len(usage_map)}">']
    out.extend(f'  <i18n_binding key="{escape(k)}" refs="{len(locs)}" rendered_in="{escape(", ".join(locs[:12]))}"/>' for k, locs in usage_map.items())
    out.append("</supergraph_i18n_map>\n")
    return "\n".join(out), [f"Tracked Code i18n Keys: [bold cyan]{len(usage_map)}[/bold cyan]"]


def _extract_flat_values(data: object, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(data, dict):
        return out
    for k, val in data.items():
        if k == "uiDict" and isinstance(val, dict) and not prefix:
            out.update(_extract_flat_values(val, ""))
            continue
        full = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(val, dict):
            out.update(_extract_flat_values(val, full))
        else:
            out[full] = str(val)
    return out


def _insert_key_preserving_topology(raw_obj: dict, dotted_key: str, placeholder: str) -> None:
    target_dict = raw_obj["uiDict"] if isinstance(raw_obj.get("uiDict"), dict) else raw_obj
    if any("." in str(k) for k in target_dict.keys()) or "." not in dotted_key:
        target_dict[dotted_key] = placeholder
        return
    cur = target_dict
    for seg in dotted_key.split(".")[:-1]:
        if not isinstance(cur.get(seg), dict):
            cur[seg] = {}
        cur = cur[seg]
    cur[dotted_key.split(".")[-1]] = placeholder


def _load_domain_json_map(lang_files: dict[str, pathlib.Path]) -> tuple[dict[str, dict], dict[str, dict[str, str]]]:
    parsed, flat = {}, {}
    for lg, fp in lang_files.items():
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(obj, dict):
            parsed[lg] = obj
            flat[lg] = _extract_flat_values(obj)
    return parsed, flat


@dataclass(frozen=True)
class _DomainSyncSpec:
    dom: str
    target_keys: list[str]
    base_vals: dict[str, str]
    dry_run: bool


def _scaffold_lang_catalog(spec: _DomainSyncSpec, lg: str, obj: dict, fp: pathlib.Path) -> str | None:
    existing = _flatten_json(obj)
    missing = [k for k in spec.target_keys if k not in existing]
    if not missing:
        return None
    for mk in missing:
        _insert_key_preserving_topology(obj, mk, f"[TODO:{lg}] {spec.base_vals.get(mk, mk)}")
    if not spec.dry_run:
        fp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f"{spec.dom}/{lg}: +{len(missing)} key(s) ({', '.join(missing[:4])})"


def _sync_single_domain(dom: str, lang_files: dict[str, pathlib.Path], code_keys: set[str], is_single_dom: bool, dry_run: bool) -> list[str]:
    parsed_map, flat_vals = _load_domain_json_map(lang_files)
    if not parsed_map:
        return []
    union_k = set().union(*(_flatten_json(o) for o in parsed_map.values()))
    dom_code_k = {k for k in code_keys if is_single_dom or k.startswith(f"{dom}.")}
    spec = _DomainSyncSpec(dom, sorted(union_k | dom_code_k), flat_vals.get("en") or next(iter(flat_vals.values())), dry_run)
    acts = [_scaffold_lang_catalog(spec, lg, obj, lang_files[lg]) for lg, obj in sorted(parsed_map.items())]
    return [a for a in acts if a is not None]


def sync_i18n_catalogs(sg: RepoSupergraph, dry_run: bool = False) -> tuple[str, list[str]]:
    grouped: dict[str, dict[str, pathlib.Path]] = defaultdict(dict)
    for jp in _iter_locale_json_paths(sg):
        cls = _classify_catalog_file(sg.cfg.root, jp, sg.cfg.domain_roots)
        if cls:
            grouped[cls[0]][cls[1]] = jp
    code_keys = {k for k in _collect_key_render_locations(sg) if not k.endswith("*")}
    actions: list[str] = []
    for dom, lang_files in sorted(grouped.items()):
        actions.extend(_sync_single_domain(dom, lang_files, code_keys, len(grouped) == 1, dry_run))

    out = [f'<supergraph_i18n_sync dry_run="{str(dry_run).lower()}" domains="{len(grouped)}" updated_catalogs="{len(actions)}">']
    out.extend(f"  <scaffolded>{escape(a)}</scaffolded>" for a in actions)
    out.append("</supergraph_i18n_sync>\n")
    return "\n".join(out), [f"Mode: [bold cyan]{'DRY-RUN' if dry_run else 'SYNCED'}[/bold cyan] · Domains: [bold]{len(grouped)}[/bold] · Updated Catalogs: [bold green]{len(actions)}[/bold green]"]
