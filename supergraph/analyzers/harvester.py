from __future__ import annotations

import pathlib
import re
import subprocess
from xml.sax.saxutils import escape

from supergraph.analyzers.brick_spec import _pick_golden_exemplar
from supergraph.analyzers.pkg_dts import extract_ds_dts_signatures
from supergraph.analyzers.refactor_advisor import build_file_refactor_blueprint
from supergraph.config import SupergraphConfig
from supergraph.emitters.report_emitters import cdata_block
from supergraph.graph.builder import RepoSupergraph, build_repo_supergraph

HARVEST_CACHE_ROOT = pathlib.Path.home() / ".cache/supergraph/harvest"
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _resolve_donor_repo(repo_spec: str) -> tuple[pathlib.Path | None, str]:
    local = pathlib.Path(repo_spec).expanduser()
    if local.is_dir():
        return local.resolve(), ""
    url = f"https://github.com/{repo_spec}.git" if _REPO_SLUG_RE.match(repo_spec) else repo_spec
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", repo_spec.strip().rstrip("/").removesuffix(".git")).strip("_")
    dst = HARVEST_CACHE_ROOT / slug
    if (dst / ".git").is_dir():
        return dst, ""
    HARVEST_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["git", "clone", "--depth", "1", url, str(dst)], capture_output=True, text=True)
    if res.returncode != 0:
        return None, (res.stderr or res.stdout).strip()[:240]
    return dst, ""


def _rank_clean_donor_bricks(donor_sg: RepoSupergraph) -> list[tuple[str, str, int, float, int]]:
    ranked: list[tuple[str, str, int, float, int]] = []
    for p in sorted(donor_sg.digraph.nodes()):
        role = donor_sg.digraph.nodes[p].get("role", "")
        lines = donor_sg.digraph.nodes[p].get("lines", 0)
        if "Test" in role or not (8 <= lines <= 260):
            continue
        bp = build_file_refactor_blueprint(donor_sg, p)
        syms = donor_sg.unit_symbols(p)
        max_cc = max((getattr(s, "complexity", 1) for s in syms), default=1)
        ranked.append((p, role, lines, bp.maintainability_index, max_cc))
    return sorted(ranked, key=lambda x: (-x[3], x[4], x[2]))[:25]


def _collect_external_deps(donor_sg: RepoSupergraph, nodes: list[str]) -> list[str]:
    ext: set[str] = set()
    for p in nodes:
        if p in donor_sg.ts_files:
            ext.update(imp for imp in donor_sg.ts_files[p].imports_raw if not imp.startswith((".", "@/")))
        elif p in donor_sg.py_files:
            ext.update(imp.split(".")[0] for imp in donor_sg.py_files[p].imports_raw if imp and not imp.startswith("."))
        elif p in donor_sg.go_files:
            ext.update(imp for imp in donor_sg.go_files[p].imports_raw if "." in imp.split("/")[0])
    return sorted(ext)[:25]


def _emit_donor_code_blocks(donor_sg: RepoSupergraph, nodes: list[str], depths: dict[str, int]) -> list[str]:
    out = [f'  <donor_slice files="{len(nodes)}">']
    for p in nodes[:8]:
        body = (donor_sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore") if depths[p] == 0 else donor_sg.unit_skeleton(p)
        if body:
            out.append(f'    <file path="{escape(p)}" depth="{depths[p]}">{cdata_block(body)}</file>')
    out.append("  </donor_slice>")
    return out


def _emit_local_adaptation(local_sg: RepoSupergraph, donor_role: str) -> list[str]:
    out = ["  <local_adaptation_context>"]
    ds_pkg = local_sg.cfg.design_system_pkg
    if ds_pkg:
        for iname, sig in extract_ds_dts_signatures(local_sg.cfg.root, ds_pkg, limit=8).items():
            out.append(f'    <local_ds_contract pkg="{escape(ds_pkg)}" name="{escape(iname)}">{escape(sig)}</local_ds_contract>')
    exemplar = _pick_golden_exemplar(local_sg, donor_role, "")
    if exemplar:
        out.append(f'    <local_golden_exemplar path="{escape(exemplar)}" role="{escape(donor_role)}">{cdata_block(local_sg.unit_skeleton(exemplar))}</local_golden_exemplar>')
    out.append("  </local_adaptation_context>")
    return out


def harvest_donor_atlas(repo_spec: str) -> tuple[str, list[str]]:
    """Shallow-clone donor repo & rank cleanest reusable bricks by MI and CC."""
    donor_dir, err = _resolve_donor_repo(repo_spec)
    if not donor_dir:
        return f'<supergraph_harvest repo="{escape(repo_spec)}" error="{escape(err)}"/>\n', [f"[red]Harvest clone failed:[/red] {err}"]
    donor_sg = build_repo_supergraph(SupergraphConfig.load(donor_dir))
    top = _rank_clean_donor_bricks(donor_sg)
    out = [f'<supergraph_harvest_atlas repo="{escape(repo_spec)}" total_nodes="{donor_sg.digraph.number_of_nodes()}" top_clean_bricks="{len(top)}">']
    for p, role, ln, mi, cc in top:
        out.append(f'  <candidate path="{escape(p)}" role="{escape(role)}" lines="{ln}" mi="{mi}" max_cc="{cc}"/>')
    out.append("</supergraph_harvest_atlas>\n")
    return "\n".join(out), [f"Donor: [bold cyan]{repo_spec}[/bold cyan] · Modules: [bold]{donor_sg.digraph.number_of_nodes()}[/bold] · Top Clean Bricks: [bold green]{len(top)}[/bold green]"]


def harvest_transplant_passport(local_sg: RepoSupergraph, repo_spec: str, target: str) -> tuple[str, list[str]]:
    """Slice a donor brick subgraph & emit Transplant Passport adapted to local design system & exemplars."""
    donor_dir, err = _resolve_donor_repo(repo_spec)
    if not donor_dir:
        return f'<supergraph_harvest repo="{escape(repo_spec)}" error="{escape(err)}"/>\n', [f"[red]Harvest clone failed:[/red] {err}"]
    donor_sg = build_repo_supergraph(SupergraphConfig.load(donor_dir))
    seeds = donor_sg.resolve_query_targets(target)
    if not seeds:
        return f'<supergraph_harvest repo="{escape(repo_spec)}" error="Target not found: {escape(target)}"/>\n', [f"[red]Target not found in donor:[/red] {target}"]

    depths, _ = donor_sg.slice_subgraph(seeds[:2], forward_hops=2, reverse_hops=0)
    nodes = sorted(depths.keys(), key=lambda p: (depths[p], p))
    ext_deps = _collect_external_deps(donor_sg, nodes)
    donor_role = donor_sg.digraph.nodes[seeds[0]].get("role", "BE_Module")

    out = [f'<supergraph_transplant_passport donor="{escape(repo_spec)}" target="{escape(seeds[0])}" role="{escape(donor_role)}" slice_files="{len(nodes)}">']
    out.append("  <transplant_protocol>Adapt donor_slice into local project conventions using local_adaptation_context; replace donor foreign_dependencies with local design system or stdlib equivalents.</transplant_protocol>")
    out.append(f'  <foreign_dependencies count="{len(ext_deps)}">{escape(", ".join(ext_deps))}</foreign_dependencies>')
    out.extend(_emit_local_adaptation(local_sg, donor_role))
    out.extend(_emit_donor_code_blocks(donor_sg, nodes, depths))
    out.append("</supergraph_transplant_passport>\n")
    summary = [f"Transplant: [bold cyan]{seeds[0]}[/bold cyan] ({len(nodes)} files) · Foreign Deps: [bold yellow]{len(ext_deps)}[/bold yellow]"]
    return "\n".join(out), summary
