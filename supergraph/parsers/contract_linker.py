from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass
from supergraph.config import SupergraphConfig
from supergraph.parsers.py_parser import PyFileInfo, PyRoute
from supergraph.parsers.ts_parser import TsFileInfo, TsHttpCall


@dataclass
class RestContractLink:
    fe_file: str
    fe_fn: str
    method: str
    fe_endpoint: str
    be_file: str | None
    be_handler: str | None
    be_route: str | None
    be_lineno: int | None


def _ep_matches_route(fe_ep: str, be_route: str) -> bool:
    fe_segs = [s for s in fe_ep.strip("/").split("/") if s]
    be_segs = [s for s in be_route.strip("/").split("/") if s]
    if len(fe_segs) != len(be_segs):
        return False
    return all(fs.startswith("{") or bs.startswith("{") or fs == bs for fs, bs in zip(fe_segs, be_segs))


def _match_single_call(hc: TsHttpCall, be_routes: list[tuple[str, PyRoute]]) -> tuple[str, PyRoute] | None:
    for bf, r in be_routes:
        if r.method == hc.method and _ep_matches_route(hc.endpoint_pattern, r.path):
            return bf, r
    return None


def _go_routes_as_py(go_files: dict | None) -> list[tuple[str, PyRoute]]:
    if not go_files:
        return []
    out: list[tuple[str, PyRoute]] = []
    for gf in go_files.values():
        for method, raw_p, ln in gf.routes:
            norm_p = raw_p if raw_p.startswith("/v1") else f"/v1/{raw_p.lstrip('/')}"
            out.append((gf.rel_path, PyRoute(method=method, path=norm_p, handler=f"go_L{ln}", lineno=ln)))
    return out


def _build_rest_link(rel_path: str, hc: TsHttpCall, be_routes: list[tuple[str, PyRoute]]) -> RestContractLink:
    hit = _match_single_call(hc, be_routes)
    if not hit:
        return RestContractLink(rel_path, hc.caller_fn, hc.method, hc.endpoint_pattern, None, None, None, None)
    return RestContractLink(rel_path, hc.caller_fn, hc.method, hc.endpoint_pattern, hit[0], hit[1].handler, hit[1].path, hit[1].lineno)


def _link_file_calls(tf: TsFileInfo, be_routes: list[tuple[str, PyRoute]], barrels: set[str], only_sdk: set[str] | None) -> list[RestContractLink]:
    is_barrel = any(tf.rel_path.endswith(b) for b in barrels)
    out: list[RestContractLink] = []
    for hc in tf.http_calls:
        if only_sdk is None or not is_barrel or hc.caller_fn in only_sdk:
            out.append(_build_rest_link(tf.rel_path, hc, be_routes))
    return out


def link_fe_be_contracts(
    ts_files: dict[str, TsFileInfo],
    py_files: dict[str, PyFileInfo],
    only_sdk_fns: set[str] | None = None,
    go_files: dict | None = None,
    api_barrels: set[str] | None = None,
) -> list[RestContractLink]:
    be_routes = [(pf.rel_path, r) for pf in py_files.values() for r in pf.routes] + _go_routes_as_py(go_files)
    barrels = api_barrels or {"tarotApi.ts", "apiClient.ts", "api.ts"}
    links: list[RestContractLink] = []
    for tf in ts_files.values():
        links.extend(_link_file_calls(tf, be_routes, barrels, only_sdk_fns))
    return sorted(links, key=lambda x: (x.fe_endpoint, x.method, x.fe_fn))


def _read_declared_env_vars(root: pathlib.Path) -> set[str]:
    declared: set[str] = set()
    for name in (".env.example", ".env.sample", "apps/backend/.env.example"):
        p = root / name
        if p.is_file():
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = re.match(r"^\s*([A-Z][A-Z0-9_]+)\s*=", line)
                if m:
                    declared.add(m.group(1))
    return declared


def _collect_env_usages(ts_subset: list[TsFileInfo], py_subset: list[PyFileInfo], go_subset: list | None = None) -> dict[str, list[str]]:
    usages: dict[str, list[str]] = {}
    for tf in ts_subset:
        for ev, ln in tf.env_vars:
            usages.setdefault(ev, []).append(f"{tf.rel_path}:{ln}")
    for pf in py_subset:
        for ev, dflt, ln in pf.env_vars:
            suffix = f" (default={dflt})" if dflt is not None else ""
            usages.setdefault(ev, []).append(f"{pf.rel_path}:{ln}{suffix}")
    for gf in (go_subset or []):
        for ev, ln in gf.env_vars:
            usages.setdefault(ev, []).append(f"{gf.rel_path}:{ln}")
    return usages


def _load_master_i18n(cfg: SupergraphConfig) -> dict[str, str]:
    if not cfg.i18n_master_json:
        return {}
    p = cfg.root / cfg.i18n_master_json
    if not p.is_file():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    return raw.get("uiDict", raw) if isinstance(raw, dict) else {}


def _find_missing_i18n(master_dict: dict[str, str], static_k: set[str], prefix_k: set[str]) -> list[str]:
    if not master_dict:
        return []
    missing = [k for k in sorted(static_k) if k not in master_dict]
    for pk in sorted(prefix_k):
        if not any(mk.startswith(pk) for mk in master_dict):
            missing.append(f"{pk}*")
    return missing


def _audit_i18n_subset(cfg: SupergraphConfig, ts_subset: list[TsFileInfo]) -> dict:
    master_dict = _load_master_i18n(cfg)
    static_k: set[str] = set()
    prefix_k: set[str] = set()
    for tf in ts_subset:
        for k, is_p, _ in tf.i18n_keys:
            (prefix_k if is_p else static_k).add(k)
    domains = sorted({k.split(".")[0] for k in (static_k | prefix_k) if "." in k})
    return {
        "master_file": cfg.i18n_master_json,
        "static_count": len(static_k),
        "dynamic_prefixes": sorted(prefix_k),
        "domains": domains,
        "missing_in_master": _find_missing_i18n(master_dict, static_k, prefix_k),
    }


def audit_env_and_i18n(cfg: SupergraphConfig, ts_subset: list[TsFileInfo], py_subset: list[PyFileInfo], go_subset: list | None = None) -> tuple[dict, dict]:
    declared = _read_declared_env_vars(cfg.root)
    usages = _collect_env_usages(ts_subset, py_subset, go_subset)
    builtin_flags = {"DEV", "PROD", "MODE", "VITEST"}
    undoc = sorted(k for k in usages if declared and k not in declared and k not in builtin_flags)
    return {"usages": usages, "undocumented": undoc}, _audit_i18n_subset(cfg, ts_subset)
