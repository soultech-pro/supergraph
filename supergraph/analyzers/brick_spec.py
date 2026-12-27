from __future__ import annotations

from xml.sax.saxutils import escape

from supergraph.analyzers.ai_scaffolding import number_lines
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.pkg_dts import extract_ds_dts_signatures
from supergraph.analyzers.refactor_advisor import build_file_refactor_blueprint
from supergraph.emitters.report_emitters import cdata_block, emit_findings_block
from supergraph.graph.builder import RepoSupergraph


def _pick_golden_exemplar(sg: RepoSupergraph, role: str, exclude_path: str) -> str | None:
    best_p, best_score = None, -1.0
    for p in sorted(sg.digraph.nodes()):
        if p == exclude_path or sg.digraph.nodes[p].get("role") != role or p.endswith(("index.ts", "__init__.py")):
            continue
        lines = sg.digraph.nodes[p].get("lines", 0)
        if not (25 <= lines <= 190):
            continue
        bp = build_file_refactor_blueprint(sg, p)
        if bp.maintainability_index > best_score:
            best_p, best_score = p, bp.maintainability_index
    return best_p


def _emit_brick_contracts(sg: RepoSupergraph, target_path: str) -> list[str]:
    out = ["  <contracts_and_design_system>"]
    for c in sg.contracts:
        if c.fe_file == target_path or c.be_file == target_path:
            out.append(f'    <rest_contract method="{c.method}" endpoint="{escape(c.fe_endpoint)}" fe="{escape(c.fe_file)}:{escape(c.fe_fn)}" be="{escape(c.be_file or "UNMATCHED")}:{escape(c.be_handler or "")}"/>')
    if target_path in sg.ts_files and sg.cfg.design_system_pkg:
        for iname, sig in extract_ds_dts_signatures(sg.cfg.root, sg.cfg.design_system_pkg, limit=10).items():
            out.append(f'    <ds_prop_signature pkg="{escape(sg.cfg.design_system_pkg)}" interface="{escape(iname)}">{escape(sig)}</ds_prop_signature>')
    for dep in sorted(sg.digraph.successors(target_path))[:8]:
        skel = sg.unit_skeleton(dep)
        if skel:
            out.append(f'    <imported_skeleton path="{escape(dep)}">{cdata_block(skel)}</imported_skeleton>')
    out.append("  </contracts_and_design_system>")
    return out


def build_brick_spec_xml(sg: RepoSupergraph, target_path: str, goal: str = "") -> tuple[str, list[str]]:
    """Build 12-25 KB AI Synthesis Specification Passport for refactoring or completing a target brick."""
    bp = build_file_refactor_blueprint(sg, target_path)
    clusters = compute_split_clusters(sg, target_path)
    findings = run_clean_code_audit(sg, scope_paths={target_path})
    exemplar = _pick_golden_exemplar(sg, bp.role, target_path)
    raw_src = (sg.cfg.root / target_path).read_text(encoding="utf-8", errors="ignore")

    out = [f'<supergraph_brick_spec target="{escape(target_path)}" role="{bp.role}" lines="{bp.lines}" mi="{bp.maintainability_index}" lcom4_clusters="{len(clusters)}">']
    proto_msg = "Brick Technical Passport. Follow golden_exemplar conventions, preserve contracts_and_design_system signatures, resolve clean_code_findings & extraction_goals, and output ONLY surgical <<<FILE / <<<SEARCH / === / >>> patch blocks ready for `supergraph apply --clip --diff`."
    out.append(f"  <synthesis_protocol>{escape(proto_msg)}</synthesis_protocol>")
    if goal:
        out.append(f"  <mission_goal>{escape(goal)}</mission_goal>")
    out.append("  <extraction_goals>")
    for idx, cl in enumerate(clusters[:6], 1):
        out.append(f'    <cohesion_cluster id="{idx}" symbols="{escape(", ".join(cl))}"/>')
    for sug in bp.suggestions:
        out.append(f'    <suggestion kind="{sug.kind}" title="{escape(sug.title)}" members="{escape(", ".join(sug.members[:10]))}"/>')
    out.append("  </extraction_goals>")
    out.extend(emit_findings_block(findings, "  "))
    if exemplar:
        ex_body = sg.unit_skeleton(exemplar) if sg.digraph.nodes[exemplar].get("lines", 0) > 110 else (sg.cfg.root / exemplar).read_text(encoding="utf-8", errors="ignore")
        out.append(f'  <golden_exemplar path="{escape(exemplar)}" role="{bp.role}">{cdata_block(ex_body)}</golden_exemplar>')
    out.extend(_emit_brick_contracts(sg, target_path))
    out.append(f'  <target_numbered_source path="{escape(target_path)}">{cdata_block(number_lines(raw_src))}</target_numbered_source>')
    out.append("</supergraph_brick_spec>\n")

    summary = [f"Brick: [bold cyan]{target_path}[/bold cyan] ({bp.role}, MI={bp.maintainability_index}, LCOM4={len(clusters)}) · Exemplar: [bold green]{exemplar or 'none'}[/bold green]"]
    return "\n".join(out), summary
