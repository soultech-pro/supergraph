from __future__ import annotations

from xml.sax.saxutils import escape

from supergraph.analyzers.clean_code import AuditFinding, run_clean_code_audit
from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.external_tools import ToolCheckResult
from supergraph.analyzers.refactor_advisor import build_file_refactor_blueprint
from supergraph.graph.builder import RepoSupergraph, pure_python_pagerank
from supergraph.parsers.contract_linker import audit_env_and_i18n


def cdata_block(code: str) -> str:
    safe = code.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[\n{safe}\n]]>"


def d1_collaborators(sg: RepoSupergraph, depths: dict[str, int]) -> list[str]:
    out: list[str] = []
    for p, d in depths.items():
        if d == 1 and not sg.cfg.is_barrel_path(p) and not p.endswith(("App.tsx", "index.ts", "index.tsx")):
            out.append(p)
    return out


def _count_severities(findings: list[AuditFinding]) -> tuple[int, int, int]:
    errs, warns, infos = 0, 0, 0
    for f in findings:
        if f.severity == "error":
            errs += 1
        elif f.severity == "warn":
            warns += 1
        else:
            infos += 1
    return errs, warns, infos


def emit_findings_block(findings: list[AuditFinding], indent: str = "  ") -> list[str]:
    errs, warns, infos = _count_severities(findings)
    lines = [f'{indent}<clean_code_findings total="{len(findings)}" errors="{errs}" warnings="{warns}" info="{infos}">']
    for f in findings:
        lines.append(f'{indent}  <finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}" line="{f.line}">{escape(f.message)}</finding>')
    lines.append(f"{indent}</clean_code_findings>")
    return lines


def _emit_hubs_and_db_xml(sg: RepoSupergraph) -> list[str]:
    top_hubs = sorted(pure_python_pagerank(sg.digraph).items(), key=lambda x: x[1], reverse=True)[:18]
    db_models = [(p, pf.db_tables) for p, pf in sorted(sg.py_files.items()) if pf.db_tables]
    out = ["  <architectural_hubs>"]
    for p, score in top_hubs:
        ca, ce, inst = sg.martin_metrics(p)
        out.append(f'    <hub path="{escape(p)}" role="{sg.digraph.nodes[p].get("role", "")}" ca_callers="{ca}" ce_callees="{ce}" instability="{inst}" centrality="{score:.4f}"/>')
    out.extend(["  </architectural_hubs>", f'  <database_models files="{len(db_models)}">'])
    out.extend(f'    <model_file path="{escape(p)}" tables="{escape(",".join(t))}"/>' for p, t in db_models)
    out.append("  </database_models>")
    return out


def emit_repo_map_xml(sg: RepoSupergraph) -> str:
    env_info, i18n_info = audit_env_and_i18n(sg.cfg, list(sg.ts_files.values()), list(sg.py_files.values()), list(sg.go_files.values()))
    cycles, dead = sg.find_cycles(), sg.find_dead_ts_exports()
    out = [f'<supergraph_repo_map root="{escape(str(sg.cfg.root))}" preset="{sg.cfg.preset}" ts_files="{len(sg.ts_files)}" py_files="{len(sg.py_files)}" go_files="{len(sg.go_files)}" edges="{sg.digraph.number_of_edges()}" contracts="{len(sg.contracts)}" cycles="{len(cycles)}" dead_ts_exports="{len(dead)}">']
    out.extend(_emit_hubs_and_db_xml(sg))
    out.append(f'  <rest_contracts count="{len(sg.contracts)}">')
    for c in sg.contracts:
        st = "MATCHED" if c.be_file else "UNMATCHED"
        out.append(f'    <contract status="{st}" sdk_fn="{escape(c.fe_fn)}" method="{c.method}" endpoint="{escape(c.fe_endpoint)}" be_file="{escape(c.be_file or "")}" be_handler="{escape(c.be_handler or "")}"/>')
    out.extend(["  </rest_contracts>", f'  <dead_ts_exports count="{len(dead)}">'])
    out.extend(f'    <unused_export file="{escape(p)}" symbol="{escape(s)}" line="{ln}"/>' for p, s, ln in dead[:40])
    out.extend(["  </dead_ts_exports>", f'  <circular_dependencies count="{len(cycles)}">'])
    out.extend(f'    <cycle chain="{escape(" -> ".join(c + [c[0]]))}"/>' for c in cycles)
    out.extend(["  </circular_dependencies>", "  <env_summary>"])
    for ev, locs in sorted(env_info["usages"].items()):
        out.append(f'    <env name="{escape(ev)}" refs="{len(locs)}" undocumented="{str(ev in env_info["undocumented"]).lower()}"/>')
    out.extend(["  </env_summary>", f'  <i18n_summary master="{escape(i18n_info["master_file"] or "none")}" static_keys="{i18n_info["static_count"]}" missing_count="{len(i18n_info["missing_in_master"])}"/>', "</supergraph_repo_map>\n"])
    return "\n".join(out)


def emit_audit_xml(sg: RepoSupergraph, findings: list[AuditFinding], tool_checks: list[ToolCheckResult] | None = None, scope_label: str = "ALL") -> str:
    out = [f'<supergraph_audit root="{escape(str(sg.cfg.root))}" scope="{escape(scope_label)}">']
    out.extend(emit_findings_block(findings, "  "))
    if tool_checks is not None:
        out.append("  <external_linters>")
        out.extend(f'    <tool name="{escape(tc.tool)}" exit_code="{tc.exit_code}">{cdata_block(tc.output)}</tool>' for tc in tool_checks)
        out.append("  </external_linters>")
    out.append("</supergraph_audit>\n")
    return "\n".join(out)


def emit_symbol_xml(sg: RepoSupergraph, symbol_name: str, resolution: str = "ast-heuristic") -> str:
    out = [f'<supergraph_symbol name="{escape(symbol_name)}" resolution="{resolution}">']
    for sec, items in sg.trace_symbol(symbol_name).items():
        out.append(f'  <{sec} count="{len(items)}">')
        out.extend(f"    <hit>{escape(it)}</hit>" for it in items)
        out.append(f"  </{sec}>")
    out.append("</supergraph_symbol>\n")
    return "\n".join(out)


def _emit_single_plan_target(sg: RepoSupergraph, s: str) -> list[str]:
    bp = build_file_refactor_blueprint(sg, s)
    clusters = compute_split_clusters(sg, s)
    out = [f'  <target path="{escape(s)}" role="{bp.role}" lines="{bp.lines}" maintainability_index="{bp.maintainability_index}" ca_callers="{bp.ca}" ce_callees="{bp.ce}" instability="{bp.instability}" cohesion_clusters="{len(clusters)}">']
    out.extend(f'    <cohesion_cluster id="{i}" symbols="{escape(", ".join(cl))}"/>' for i, cl in enumerate(clusters[:8], 1))
    if bp.props_matrix:
        out.append(f'    <react_props interface="{escape(bp.props_name or "")}" count="{len(bp.props_matrix)}">')
        out.extend(f'      <prop name="{escape(pd.name)}" status="{pd.status}" reads="{pd.reads}" callback="{str(pd.is_callback).lower()}" forwarded_to="{escape(",".join(pd.forwarded_to))}"/>' for pd in bp.props_matrix)
        out.append("    </react_props>")
    if bp.suggestions:
        out.append(f'    <extraction_blueprints count="{len(bp.suggestions)}">')
        out.extend(f'      <blueprint kind="{it.kind}" title="{escape(it.title)}" rationale="{escape(it.rationale)}" members="{escape(", ".join(it.members))}"/>' for it in bp.suggestions)
        out.append("    </extraction_blueprints>")
    out.append("  </target>")
    return out


def emit_refactor_plan_xml(sg: RepoSupergraph, targets: list[str], seeds: list[str], include_findings: bool = True) -> str:
    depths, _ = sg.slice_subgraph(seeds, forward_hops=2, reverse_hops=1)
    tests = sg.impacted_tests(seeds, extra_nodes=d1_collaborators(sg, depths))
    out = [f'<supergraph_refactor_plan targets="{escape("+".join(targets))}" seeds="{len(seeds)}">']
    for s in seeds:
        out.extend(_emit_single_plan_target(sg, s))
    if include_findings:
        out.extend(emit_findings_block(run_clean_code_audit(sg, scope_paths=set(depths.keys())), "  "))
    out.append(f'  <verification_tests count="{len(tests)}">')
    out.extend(f'    <run_test path="{escape(t)}"/>' for t in tests)
    out.extend(["  </verification_tests>", "</supergraph_refactor_plan>\n"])
    return "\n".join(out)
