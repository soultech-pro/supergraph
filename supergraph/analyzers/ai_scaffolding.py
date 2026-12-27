from __future__ import annotations

import pathlib
import subprocess
from xml.sax.saxutils import escape

from supergraph.analyzers.events_adr import extract_adr_invariants
from supergraph.analyzers.pkg_dts import extract_ds_dts_signatures, read_npm_subpath_exports
from supergraph.graph.builder import RepoSupergraph

PROFILES: dict[str, tuple[int, int]] = {"tiny": (22, 1), "std": (65, 2), "deep": (140, 3)}
LAYER_RANK = {
    "BE_Domain": 1, "FE_00_Quark": 1, "FE_00_Skeleton": 1, "FE_SDK": 2, "FE_Store": 2,
    "BE_Repository": 2, "BE_InfraAdapter": 2, "BE_UseCase": 3, "FE_01_Atom": 3,
    "FE_02_Molecule": 4, "BE_Router": 4, "FE_03_Organism": 5, "FE_04_Template": 5,
    "FE_05_Screen": 6, "FE_Module": 6, "BE_Module": 6, "FE_Test": 7, "BE_Test": 7,
}


def number_lines(code: str, start_line: int = 1) -> str:
    lines = code.splitlines()
    width = max(3, len(str(start_line + len(lines))))
    return "\n".join(f"{idx:0{width}d}| {ln}" for idx, ln in enumerate(lines, start_line))


def read_package_exports(repo_root: pathlib.Path, pkg_name: str) -> dict[str, list[str]]:
    return read_npm_subpath_exports(repo_root, pkg_name)


def emit_exports_xml(repo_root: pathlib.Path, pkg_name: str) -> tuple[str, list[str]]:
    paths = read_npm_subpath_exports(repo_root, pkg_name).get(pkg_name, [])
    out = [f'<supergraph_pkg_exports package="{escape(pkg_name)}" count="{len(paths)}">']
    out.extend(f"  <import_path>{escape(p)}</import_path>" for p in paths)
    out.append("</supergraph_pkg_exports>\n")
    return "\n".join(out), [f"Package: [bold cyan]{pkg_name}[/bold cyan] · Valid Subpath Imports: [bold green]{len(paths)}[/bold green]"]


def _pinned_hub_lines(sg: RepoSupergraph, depths: dict[str, int]) -> list[str]:
    pinned: list[str] = []
    for p in sorted(depths.keys()):
        ca = sg.digraph.in_degree(p)
        if not sg.cfg.is_barrel_path(p) and ca >= 2:
            pinned.append(f"    <do_not_break>{escape(f'{p} (Ca={ca} callers — preserve exported signatures)')}</do_not_break>")
    return pinned[:12]


def _ds_invariant_lines(sg: RepoSupergraph, depths: dict[str, int]) -> list[str]:
    ds_pkg = sg.cfg.design_system_pkg
    if not ds_pkg:
        return []
    out: list[str] = []
    ds_exp = read_npm_subpath_exports(sg.cfg.root, ds_pkg).get(ds_pkg, [])
    if ds_exp:
        out.append(f'    <valid_ds_subpaths pkg="{escape(ds_pkg)}">{escape(", ".join(ds_exp[:35]))}</valid_ds_subpaths>')
    if any(p in sg.ts_files for p in depths):
        for iname, sig in extract_ds_dts_signatures(sg.cfg.root, ds_pkg, limit=8).items():
            out.append(f'    <dts_prop_contract name="{escape(iname)}">{escape(sig)}</dts_prop_contract>')
    return out


def build_invariants_xml(sg: RepoSupergraph, depths: dict[str, int], used_sdk: set[str]) -> str:
    contracts = [f"{c.method} {c.fe_endpoint} ({c.fe_fn} -> {c.be_handler})" for c in sg.contracts if c.fe_fn in used_sdk and c.be_file]
    out = ["  <invariants>", *_pinned_hub_lines(sg, depths)]
    out.extend(f"    <contract_lock>{escape(c_str)}</contract_lock>" for c_str in contracts[:12])
    out.extend(_ds_invariant_lines(sg, depths))
    out.extend(f'    <adr_decision id="{escape(aid)}">{escape(txt)}</adr_decision>' for aid, txt in extract_adr_invariants(sg, sorted(depths.keys())))
    out.append("  </invariants>")
    return "\n".join(out)


def build_edit_order_xml(sg: RepoSupergraph, focus_files: list[str]) -> str:
    ordered = sorted(set(focus_files), key=lambda p: (LAYER_RANK.get(sg.digraph.nodes[p].get("role", ""), 5), sg.digraph.out_degree(p), p))
    out = [f'  <edit_order count="{len(ordered)}">']
    for idx, p in enumerate(ordered, 1):
        role = sg.digraph.nodes[p].get("role", "") if p in sg.digraph else ""
        out.append(f'    <step order="{idx}" path="{escape(p)}" role="{role}"/>')
    out.append("  </edit_order>")
    return "\n".join(out)


def build_delta_xml(sg: RepoSupergraph) -> tuple[str, list[str]]:
    stat = subprocess.run(["git", "diff", "--stat"], cwd=sg.cfg.root, capture_output=True, text=True).stdout.strip()
    porcelain = subprocess.run(["git", "status", "--short"], cwd=sg.cfg.root, capture_output=True, text=True).stdout.strip()
    rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=sg.cfg.root, capture_output=True, text=True).stdout.strip()
    xml = (
        f'<supergraph_delta git_rev="{escape(rev)}">\n'
        f"  <git_status><![CDATA[\n{porcelain or 'clean'}\n]]></git_status>\n"
        f"  <diff_stat><![CDATA[\n{stat or 'no unstaged diff'}\n]]></diff_stat>\n"
        "</supergraph_delta>\n"
    )
    cnt = len(porcelain.splitlines()) if porcelain else 0
    return xml, [f"HEAD: [bold cyan]{rev}[/bold cyan] · Modified/Untracked Files: [bold yellow]{cnt}[/bold yellow]"]
