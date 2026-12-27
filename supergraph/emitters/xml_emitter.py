from __future__ import annotations

from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from supergraph.analyzers.budget_packer import pack_code_context_smart
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.cohesion import extract_surgical_function_slice
from supergraph.emitters.report_emitters import (
    cdata_block,
    d1_collaborators,
    emit_audit_xml,
    emit_findings_block,
    emit_refactor_plan_xml,
    emit_repo_map_xml,
    emit_symbol_xml,
)
from supergraph.graph.builder import RepoSupergraph
from supergraph.parsers.contract_linker import audit_env_and_i18n

__all__ = [
    "SliceOptions",
    "d1_collaborators",
    "emit_audit_xml",
    "emit_findings_block",
    "emit_refactor_plan_xml",
    "emit_repo_map_xml",
    "emit_slice_xml",
    "emit_symbol_xml",
]


@dataclass
class SliceOptions:
    query: str
    seeds: list[str]
    depths: dict[str, int]
    used_sdk_fns: set[str]
    full_code_max_depth: int = 1
    budget_kb: int | None = None
    ai_brief: bool = True
    surgical_fns: dict[str, str] = field(default_factory=dict)
    include_findings: bool = True
    mode: str = "depth"
    error_lines: dict[str, list[int]] = field(default_factory=dict)
    reserve_bytes: int = 0


def _format_topology_node(sg: RepoSupergraph, path: str, d: int, mode: str) -> str:
    ca, ce, instab = sg.martin_metrics(path)
    syms = ",".join(f"{s.kind}:{s.name}(cc={s.complexity})" for s in sg.unit_symbols(path)[:10] if not getattr(s, "is_protocol", False))
    role = sg.digraph.nodes[path].get("role", "Contract_Asset")
    lines = sg.digraph.nodes[path].get("lines", 0)
    if not syms and path not in sg.ts_files and path not in sg.py_files and path not in sg.go_files:
        return f'    <node path="{escape(path)}" depth="{d}" mode="asset" role="{role}" ca="{ca}" ce="{ce}" instability="{instab}"/>'
    extra = ""
    if path in sg.ts_files and sg.ts_files[path].design_system_pkgs:
        extra = f' design_system="{escape(",".join(sg.ts_files[path].design_system_pkgs))}"'
    elif path in sg.py_files and sg.py_files[path].db_tables:
        extra = f' db_tables="{escape(",".join(sg.py_files[path].db_tables))}"'
    return f'    <node path="{escape(path)}" depth="{d}" mode="{escape(mode)}" role="{role}" lines="{lines}" ca="{ca}" ce="{ce}" instability="{instab}"{extra} symbols="{escape(syms)}"/>'


def _is_active_contract(sg: RepoSupergraph, c, opts: SliceOptions) -> bool:
    if c.fe_fn in opts.used_sdk_fns or c.be_file in opts.seeds:
        return True
    return c.fe_file in opts.depths and not sg.cfg.is_api_barrel_path(c.fe_file)


def _emit_blast_and_contracts(sg: RepoSupergraph, opts: SliceOptions) -> list[str]:
    blast = sg.blast_radius(opts.seeds)
    tests = sg.impacted_tests(opts.seeds, extra_nodes=d1_collaborators(sg, opts.depths))
    contracts = [c for c in sg.contracts if _is_active_contract(sg, c, opts)]
    out = [f'  <blast_radius callers_count="{len(blast)}" impacted_tests="{len(tests)}">']
    out.extend(f'    <test_to_run path="{escape(tp)}"/>' for tp in tests[:20])
    out.extend(f'    <caller path="{escape(cp)}" hop="{hop}" role="{sg.digraph.nodes[cp].get("role", "")}"/>' for cp, hop in blast[:25])
    out.extend(["  </blast_radius>", f'  <rest_contracts count="{len(contracts)}">'])
    for c in contracts:
        st = "MATCHED" if c.be_file else "UNMATCHED"
        out.append(f'    <contract status="{st}" sdk_fn="{escape(c.fe_fn)}" method="{c.method}" endpoint="{escape(c.fe_endpoint)}" be_file="{escape(c.be_file or "")}" be_handler="{escape(c.be_handler or "")}" be_line="{c.be_lineno or 0}"/>')
    out.append("  </rest_contracts>")
    return out


def _emit_env_and_i18n_block(sg: RepoSupergraph, depths: dict[str, int]) -> list[str]:
    ts_sub = [sg.ts_files[p] for p in sorted(depths) if p in sg.ts_files]
    py_sub = [sg.py_files[p] for p in sorted(depths) if p in sg.py_files]
    go_sub = [sg.go_files[p] for p in sorted(depths) if p in sg.go_files]
    env_info, i18n_info = audit_env_and_i18n(sg.cfg, ts_sub, py_sub, go_sub)
    out = ["  <env_and_i18n>"]
    for ev, locs in sorted(env_info["usages"].items()):
        out.append(f'    <env name="{escape(ev)}" undocumented="{str(ev in env_info["undocumented"]).lower()}" used_in="{escape(", ".join(locs))}"/>')
    out.append(f'    <i18n master="{escape(i18n_info["master_file"] or "none")}" static_keys="{i18n_info["static_count"]}" domains="{escape(",".join(i18n_info["domains"]))}" dynamic_prefixes="{escape(",".join(i18n_info["dynamic_prefixes"]))}" missing_count="{len(i18n_info["missing_in_master"])}">')
    out.extend(f"      <missing_key>{escape(mk)}</missing_key>" for mk in i18n_info["missing_in_master"])
    out.extend(["    </i18n>", "  </env_and_i18n>"])
    return out


def _emit_api_barrel_excerpt(sg: RepoSupergraph, used_sdk_fns: set[str]) -> str | None:
    if not used_sdk_fns:
        return None
    api_path = next((p for p in sorted(sg.ts_files) if sg.cfg.is_api_barrel_path(p)), None)
    if not api_path:
        return None
    api_lines = (sg.cfg.root / api_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    excerpts = ["\n".join(api_lines[max(0, s.lineno - 1):s.end_lineno]) for s in sg.ts_files[api_path].symbols if s.name in used_sdk_fns]
    return f'    <barrel_excerpt path="{escape(api_path)}" fns="{len(excerpts)}">{cdata_block("\n\n".join(excerpts))}</barrel_excerpt>' if excerpts else None


def _emit_depth_code_entries(sg: RepoSupergraph, opts: SliceOptions, max_full: int) -> tuple[list[str], dict[str, str]]:
    entries, modes = [], {}
    for path, d in sorted(opts.depths.items(), key=lambda x: (x[1], x[0])):
        if sg.cfg.is_barrel_path(path):
            modes[path] = "barrel-excerpt"
            continue
        fn_only = opts.surgical_fns.get(path)
        sliced = extract_surgical_function_slice(sg, path, fn_only) if fn_only else None
        if sliced:
            modes[path] = f"function-slice:{fn_only}"
            entries.append(f'    <file path="{escape(path)}" depth="{d}" mode="{escape(modes[path])}">{cdata_block(sliced)}</file>')
            continue
        is_full = (opts.mode != "minimal") and (d <= max_full)
        body = (sg.cfg.root / path).read_text(encoding="utf-8", errors="ignore") if (is_full and sg.unit_skeleton(path)) else sg.unit_skeleton(path)
        if body:
            modes[path] = "full" if is_full else "skeleton"
            entries.append(f'    <file path="{escape(path)}" depth="{d}" mode="{modes[path]}">{cdata_block(body)}</file>')
    return entries, modes


def _render_slice_once(sg: RepoSupergraph, opts: SliceOptions, max_full: int) -> str:
    middle: list[str] = []
    if opts.include_findings:
        middle.extend(emit_findings_block(run_clean_code_audit(sg, scope_paths=set(opts.depths.keys())), "  "))
    middle.extend(_emit_blast_and_contracts(sg, opts))
    middle.extend(_emit_env_and_i18n_block(sg, opts.depths))
    excerpt = _emit_api_barrel_excerpt(sg, opts.used_sdk_fns)
    overhead = opts.reserve_bytes + len("\n".join(middle).encode("utf-8")) + (len(excerpt.encode("utf-8")) if excerpt else 0) + (len(opts.depths) * 180)
    if opts.mode == "smart" and opts.budget_kb is not None:
        code_entries, modes = pack_code_context_smart(sg, opts.depths, opts.error_lines, opts.surgical_fns, max(8 * 1024, opts.budget_kb * 1024 - overhead))
    else:
        code_entries, modes = _emit_depth_code_entries(sg, opts, max_full)

    out = [f'<supergraph_slice query="{escape(opts.query)}" mode="{opts.mode}" seeds="{len(opts.seeds)}" reachable_nodes="{len(opts.depths)}">']
    if opts.ai_brief:
        out.append("  <ai_instructions>Deterministic AST Supergraph Slice. Nodes with mode='full'/'error-pinned'/'function-slice' contain exact source; 'skeleton' exposes signatures/DTOs; 'omitted-by-budget' can be fetched via `sg ctx &lt;path&gt;`. Preserve &lt;rest_contracts&gt; and run &lt;test_to_run&gt;.</ai_instructions>")
    out.append("  <topology>")
    for p, d in sorted(opts.depths.items(), key=lambda x: (x[1], x[0])):
        out.append(_format_topology_node(sg, p, d, modes.get(p, "barrel-excerpt" if sg.cfg.is_barrel_path(p) else "asset")))
    out.extend(["  </topology>", *middle, "  <code_context>", *code_entries])
    if excerpt:
        out.append(excerpt)
    out.extend(["  </code_context>", "</supergraph_slice>\n"])
    return "\n".join(out)


def emit_slice_xml(sg: RepoSupergraph, opts: SliceOptions) -> str:
    if opts.mode in ("smart", "minimal"):
        return _render_slice_once(sg, opts, 0)
    depth = opts.full_code_max_depth
    while True:
        xml_str = _render_slice_once(sg, opts, depth)
        if opts.budget_kb is None or len(xml_str.encode("utf-8")) <= opts.budget_kb * 1024 or depth <= 0:
            return xml_str
        depth -= 1
