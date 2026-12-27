from __future__ import annotations
import pathlib
from dataclasses import dataclass
from xml.sax.saxutils import escape
from supergraph.graph.builder import RepoSupergraph

SERVICE_ROLES = frozenset({"FE_Store", "BE_UseCase", "BE_Repository", "BE_Domain", "GO_Pkg"})

@dataclass(frozen=True)
class FlowBundle:
    xml_text: str
    mermaid_text: str
    summary: list[str]
    depths: dict[str, int]
    edge_calls: dict[tuple[str, str], list[str]]
    contracts: list

@dataclass(frozen=True)
class EntrypointSummary:
    target_id: str
    role: str
    reach_count: int
    services: list[str]
    endpoints: list[str]
    db_tables: list[str]

def _file_symbols_map(sg: RepoSupergraph, path: str) -> dict[str, set[str]]:
    if path in sg.py_files:
        return {s.name.split(".")[-1]: set(s.inner_calls) for s in sg.py_files[path].symbols}
    if path in sg.ts_files:
        return {s.name: set(s.inner_calls) for s in sg.ts_files[path].symbols}
    if path in sg.go_files:
        return {s.name.split(".")[-1]: set(getattr(s, "inner_calls", [])) for s in sg.go_files[path].symbols}
    return {}

def _all_file_calls(sg: RepoSupergraph, path: str) -> set[str]:
    if path in sg.py_files:
        return set(sg.py_files[path].calls)
    return set(sg.ts_files[path].calls) if path in sg.ts_files else set()

def _detect_focus_symbol(sg: RepoSupergraph, seeds: list[str], raw_targets: list[str], surgical: dict[str, str]) -> dict[str, set[str]]:
    focus: dict[str, set[str]] = {p: set(fn.split(",")) for p, fn in surgical.items()}
    if len(seeds) != 1 or focus:
        return focus
    s_map = _file_symbols_map(sg, seeds[0])
    matched = {rt.split(":")[-1] for rt in raw_targets if rt.split(":")[-1] in s_map}
    return {seeds[0]: matched} if matched else {}

def _expand_intra_calls(s_map: dict[str, set[str]], start_fns: set[str]) -> set[str]:
    active, seen, queue = set(), set(start_fns), list(start_fns)
    while queue:
        calls = s_map.get(queue.pop(), set())
        active |= calls
        new_local = (calls & set(s_map.keys())) - seen
        seen |= new_local
        queue.extend(new_local)
    return active | seen

def _step_surgical_neighbors(sg: RepoSupergraph, u: str, u_calls: set[str] | None) -> list[tuple[str, list[str]]]:
    hits: list[tuple[str, list[str]]] = []
    base_calls = u_calls if u_calls is not None else _all_file_calls(sg, u)
    for v in sorted(sg.digraph.successors(u)):
        matched = sorted(base_calls & set(_file_symbols_map(sg, v).keys()))
        is_rest = sg.digraph.edges[u, v].get("kind") == "rest"
        if u_calls is None or matched or is_rest:
            hits.append((v, matched[:4]))
    return hits

def _surgical_bfs(sg: RepoSupergraph, seeds: list[str], focus_fns: dict[str, set[str]], hops: int) -> tuple[dict[str, int], dict[tuple[str, str], list[str]]]:
    depths: dict[str, int] = {s: 0 for s in seeds}
    edge_calls: dict[tuple[str, str], list[str]] = {}
    active = {p: _expand_intra_calls(_file_symbols_map(sg, p), fns) for p, fns in focus_fns.items()}
    frontier = list(seeds)
    for hop in range(1, hops + 1):
        nxt: list[str] = []
        for u in frontier:
            for v, matched in _step_surgical_neighbors(sg, u, active.get(u)):
                edge_calls[(u, v)] = matched
                if v not in depths:
                    depths[v] = hop
                    if matched:
                        active[v] = _expand_intra_calls(_file_symbols_map(sg, v), set(matched))
                    nxt.append(v)
        frontier = nxt
    return depths, edge_calls

def _compute_flow_graph(sg: RepoSupergraph, seeds: list[str], hops: int, raw_t: list[str], surgical: dict[str, str]):
    focus = _detect_focus_symbol(sg, seeds, raw_t, surgical)
    if focus:
        depths, edge_calls = _surgical_bfs(sg, seeds, focus, hops)
        used_sdk = {s for syms in edge_calls.values() for s in syms}
        lbl = ",".join(sorted(next(iter(focus.values()))))
        return depths, edge_calls, used_sdk, f"function-surgical({lbl})", lbl
    depths, used_sdk = sg.slice_subgraph(seeds, forward_hops=hops, reverse_hops=0)
    edge_calls = {
        (u, v): sorted(_all_file_calls(sg, u) & set(_file_symbols_map(sg, v).keys()))[:3]
        for u in depths for v in sg.digraph.successors(u) if v in depths
    }
    return depths, edge_calls, used_sdk, "module-slice", ""

def _contract_dto_name(sg: RepoSupergraph, c) -> str:
    pf = sg.py_files.get(c.be_file or "")
    if not pf:
        return "DTO"
    rt = next((r for r in pf.routes if r.handler == c.be_handler and r.body_model), None)
    return rt.body_model if rt and rt.body_model else "JSON"

def _collect_ui_triggers(sg: RepoSupergraph, nodes: list[str]) -> list[tuple[str, list[str], list[str]]]:
    out = []
    for p in nodes:
        tf = sg.ts_files.get(p)
        if tf:
            cbs = [f.name for i in tf.props_interfaces for f in i.fields if f.is_callback]
            sts = [sv for s in tf.symbols for sv in s.state_vars]
            if cbs or sts or tf.role in ("FE_05_Screen", "FE_Store"):
                out.append((p, cbs[:8], sts[:8]))
    return out

@dataclass(frozen=True)
class _FlowDoc:
    label: str
    mode_str: str
    depths: dict[str, int]
    edge_calls: dict[tuple[str, str], list[str]]
    ui_steps: list
    contracts: list
    dbs: list
    mmd: str

def _fullstack_actors(seed_lbl: str, stores: list[str], services: list[str], has_db: bool) -> list[str]:
    lines = ["sequenceDiagram", "  autonumber", "  actor User", f'  participant UI as "{seed_lbl}"']
    if stores:
        lines.append(f'  participant ST as "Store ({stores[0]})"')
    lines.extend(['  participant SDK as "Frontend SDK"', '  participant API as "Backend Router"'])
    if services:
        lines.append(f'  participant SVC as "Service/Repo ({", ".join(services[:2])})"')
    if has_db:
        lines.append('  participant DB as "Database"')
    return lines

def _contract_seq_lines(sg: RepoSupergraph, c, caller: str, has_svc: bool) -> list[str]:
    dto = _contract_dto_name(sg, c)
    be_t = f"{pathlib.Path(c.be_file).name}:{c.be_handler}" if c.be_file else "UNMATCHED"
    step = [f"  {caller}->>SDK: {c.fe_fn}({dto})", f"  SDK->>API: {c.method} {c.fe_endpoint} [{be_t}]"]
    if has_svc:
        step.append(f"  API->>SVC: Execute({dto})")
    step.append("  API-->>UI: Response DTO")
    return step

def _build_fullstack_sequence(sg: RepoSupergraph, seeds: list[str], nodes: list[str], contracts: list, dbs: list[tuple[str, list[str]]]) -> str:
    seed_lbl = pathlib.Path(seeds[0]).name
    stores = [pathlib.Path(p).stem for p in nodes if sg.digraph.nodes[p].get("role") == "FE_Store"]
    services = [pathlib.Path(p).stem for p in nodes if sg.digraph.nodes[p].get("role") in ("BE_UseCase", "BE_Repository")]
    lines = _fullstack_actors(seed_lbl, stores, services, bool(dbs))
    lines.append(f"  User->>UI: Trigger Event ({seed_lbl})")
    if stores:
        lines.append("  UI->>ST: Dispatch / Mutate State")
    for c in contracts[:10]:
        lines.extend(_contract_seq_lines(sg, c, "ST" if stores else "UI", bool(services)))
    src_actor = "SVC" if services else "API"
    for p, tbls in dbs[:6]:
        lines.append(f"  {src_actor}->>DB: {pathlib.Path(p).name} [{', '.join(tbls)}]")
    return "\n".join(lines) + "\n"

def _build_module_sequence(depths: dict[str, int], edge_calls: dict[tuple[str, str], list[str]], focus_lbl: str) -> str:
    ordered = sorted(depths.keys(), key=lambda p: (depths[p], p))[:12]
    aliases = {p: (f"P{i}", f"{pathlib.Path(p).stem} ({pathlib.Path(p).parent.name or 'root'})") for i, p in enumerate(ordered)}
    lines = ["sequenceDiagram", "  autonumber"]
    for p in ordered:
        aid, title = aliases[p]
        suf = f" :: {focus_lbl}" if depths[p] == 0 and focus_lbl else ""
        lines.append(f'  participant {aid} as "{title}{suf}"')
    for (u, v), syms in list(edge_calls.items())[:18]:
        if u in aliases and v in aliases and u != v:
            lines.append(f"  {aliases[u][0]}->>{aliases[v][0]}: {', '.join(syms) if syms else 'imports'}()")
    return "\n".join(lines) + "\n"

def _format_flow_xml(sg: RepoSupergraph, doc: _FlowDoc) -> str:
    nodes = sorted(doc.depths.keys(), key=lambda p: (doc.depths[p], p))
    out = [f'<supergraph_flow target="{escape(doc.label)}" mode="{escape(doc.mode_str)}" nodes="{len(nodes)}" contracts="{len(doc.contracts)}" db_files="{len(doc.dbs)}">']
    out.append(f'  <ui_triggers count="{len(doc.ui_steps)}">')
    out.extend(f'    <screen path="{escape(p)}" callbacks="{escape(",".join(c))}" state="{escape(",".join(s))}"/>' for p, c, s in doc.ui_steps)
    out.extend(["  </ui_triggers>", f'  <execution_stages count="{len(nodes)}">'])
    for p in nodes[:30]:
        via = sorted({sym for (_, v), syms in doc.edge_calls.items() if v == p for sym in syms})
        v_attr = f' called_symbols="{escape(",".join(via[:5]))}"' if via else ""
        out.append(f'    <stage hop="{doc.depths[p]}" path="{escape(p)}" role="{sg.digraph.nodes[p].get("role", "")}"{v_attr}/>')
    out.extend(["  </execution_stages>", f'  <cross_stack_contracts count="{len(doc.contracts)}">'])
    for c in doc.contracts:
        out.append(f'    <hop fe="{escape(c.fe_file)}:{escape(c.fe_fn)}" http="{c.method} {escape(c.fe_endpoint)}" dto="{escape(_contract_dto_name(sg, c))}" be="{escape(c.be_file or "UNMATCHED")}:{escape(c.be_handler or "")}"/>')
    out.extend(["  </cross_stack_contracts>", f'  <db_touchpoints count="{len(doc.dbs)}">'])
    out.extend(f'    <persistence file="{escape(p)}" tables="{escape(",".join(t))}"/>' for p, t in doc.dbs)
    out.extend(["  </db_touchpoints>", f'  <mermaid_sequence><![CDATA[\n{doc.mmd.replace("]]>", "]]]]><![CDATA[>")}]]></mermaid_sequence>', "</supergraph_flow>\n"])
    return "\n".join(out)

def build_flow_artifacts(sg: RepoSupergraph, seeds: list[str], label: str, hops: int = 3, raw_targets: list[str] | None = None, surgical: dict[str, str] | None = None) -> FlowBundle:
    depths, edge_calls, used_sdk, mode_str, focus_lbl = _compute_flow_graph(sg, seeds, hops, raw_targets or [label], surgical or {})
    nodes = sorted(depths.keys(), key=lambda p: (depths[p], p))
    ui_steps = _collect_ui_triggers(sg, nodes)
    contracts = [c for c in sg.contracts if c.fe_fn in used_sdk or c.fe_file in depths or (c.be_file and c.be_file in depths)][:20]
    dbs = [(p, sg.py_files[p].db_tables) for p in nodes if p in sg.py_files and sg.py_files[p].db_tables]
    mmd = _build_fullstack_sequence(sg, seeds, nodes, contracts, dbs) if contracts else _build_module_sequence(depths, edge_calls, focus_lbl)
    xml_txt = _format_flow_xml(sg, _FlowDoc(label, mode_str, depths, edge_calls, ui_steps, contracts, dbs, mmd))
    summary = [f"Mode: [bold magenta]{mode_str}[/bold magenta] · Surgical Nodes: [bold]{len(nodes)}[/bold] · REST Hops: [bold green]{len(contracts)}[/bold green] · DB Files: [bold gold1]{len(dbs)}[/bold gold1]"]
    return FlowBundle(xml_txt, mmd, summary, depths, edge_calls, contracts)

def _iter_granular_entrypoints(sg: RepoSupergraph) -> list[tuple[str, str, str, dict[str, set[str]]]]:
    items: list[tuple[str, str, str, dict[str, set[str]]]] = []
    for p in sorted(sg.digraph.nodes()):
        role = sg.digraph.nodes[p].get("role", "")
        if role in ("FE_05_Screen", "GO_Cmd"):
            items.append((p, p, role, {}))
        elif p in sg.py_files:
            items.extend((f"{p}:{s.name}", p, role, {p: {s.name.split(".")[-1]}}) for s in sg.py_files[p].symbols if s.is_entrypoint)
    return items

def _build_entrypoint_row(sg: RepoSupergraph, tid: str, fpath: str, role: str, focus: dict[str, set[str]]) -> EntrypointSummary:
    depths = _surgical_bfs(sg, [fpath], focus, 2)[0] if focus else sg.slice_subgraph([fpath], 3, 0)[0]
    svcs = sorted({pathlib.Path(p).stem for p in depths if sg.digraph.nodes[p].get("role", "") in SERVICE_ROLES})[:5]
    eps = sorted({f"{c.method} {c.fe_endpoint}" for c in sg.contracts if c.fe_file in depths or c.be_file in depths})[:6]
    tbls = sorted({t for p in depths if p in sg.py_files for t in sg.py_files[p].db_tables})[:6]
    return EntrypointSummary(tid, role, len(depths), svcs, eps, tbls)

def _uncalled_be_routes(sg: RepoSupergraph) -> list[str]:
    if not sg.ts_files:
        return []
    matched = {(c.be_file, c.be_handler) for c in sg.contracts if c.be_file}
    out: list[str] = []
    for p, pf in sorted(sg.py_files.items()):
        for r in pf.routes:
            if (p, r.handler) not in matched:
                out.append(f"{r.method} {r.path} ({p}:{r.handler})")
    return out

def _orphan_fe_screens(sg: RepoSupergraph) -> list[str]:
    out: list[str] = []
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role == "FE_05_Screen" and sg.digraph.in_degree(p) == 0 and not p.endswith(("App.tsx", "main.tsx")):
            out.append(p)
    return out

def _collect_orphan_diagnostics(sg: RepoSupergraph) -> tuple[list[str], list[str], list[str]]:
    orphan_fe = [f"{c.method} {c.fe_endpoint} ({c.fe_file}:{c.fe_fn})" for c in sg.contracts if not c.be_file]
    return orphan_fe, _uncalled_be_routes(sg), _orphan_fe_screens(sg)

def build_atlas_artifacts(sg: RepoSupergraph) -> tuple[str, str, list[str]]:
    entries = [_build_entrypoint_row(sg, *item) for item in _iter_granular_entrypoints(sg)]
    o_fe, o_be, o_scr = _collect_orphan_diagnostics(sg)
    mmd = "flowchart LR\n" + "\n".join(f'  E{i}["{e.target_id.split("/")[-1]}"] --> R{i}["{e.reach_count} nodes"]' for i, e in enumerate(entries[:22])) + "\n"

    out = [f'<supergraph_atlas entrypoints="{len(entries)}" unmatched_fe="{len(o_fe)}" uncalled_be="{len(o_be)}" orphan_screens="{len(o_scr)}">', "  <capabilities>"]
    for e in entries:
        out.append(f'    <entrypoint target="{escape(e.target_id)}" role="{e.role}" surgical_nodes="{e.reach_count}" services="{escape(",".join(e.services))}" endpoints="{escape(",".join(e.endpoints))}" db_tables="{escape(",".join(e.db_tables))}"/>')
    out.extend(["  </capabilities>", f'  <orphan_diagnostics unmatched_fe="{len(o_fe)}" uncalled_be="{len(o_be)}" orphan_screens="{len(o_scr)}">'])
    out.extend(f"    <unmatched_fe>{escape(i)}</unmatched_fe>" for i in o_fe[:20])
    out.extend(f"    <uncalled_be>{escape(i)}</uncalled_be>" for i in o_be[:20])
    out.extend(f"    <orphan_screen>{escape(i)}</orphan_screen>" for i in o_scr[:20])
    out.extend(["  </orphan_diagnostics>", "</supergraph_atlas>\n"])

    summary = [f"Entrypoints: [bold cyan]{len(entries)}[/bold cyan] · Unmatched FE: [bold yellow]{len(o_fe)}[/bold yellow] · Uncalled BE: [bold yellow]{len(o_be)}[/bold yellow] · Orphan Screens: [bold yellow]{len(o_scr)}[/bold yellow]"]
    return "\n".join(out), mmd, summary

from supergraph.analyzers.flow_tracer_render_tree import render_flow_tree_tty as render_flow_tree_tty
