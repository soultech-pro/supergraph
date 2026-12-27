from __future__ import annotations

from xml.sax.saxutils import escape

from supergraph.analyzers.i18n_sync import _collect_key_render_locations
from supergraph.analyzers.sql_auditor import run_sql_and_migration_audit
from supergraph.graph.builder import RepoSupergraph
from supergraph.parsers.contract_linker import audit_env_and_i18n


def _matches(q_low: str, *parts: str) -> bool:
    return (not q_low) or any(q_low in (p or "").lower() for p in parts)


def _emit_ledger_envs(sg: RepoSupergraph, q_low: str) -> tuple[list[str], int]:
    env_info, _ = audit_env_and_i18n(sg.cfg, list(sg.ts_files.values()), list(sg.py_files.values()), list(sg.go_files.values()))
    rows: list[str] = []
    for ev, locs in sorted(env_info["usages"].items()):
        joined = ", ".join(locs[:8])
        if _matches(q_low, ev, joined):
            rows.append(f'    <env_var name="{escape(ev)}" undocumented="{str(ev in env_info["undocumented"]).lower()}" readers="{escape(joined)}"/>')
    return [f'  <env_registry count="{len(rows)}">', *rows, "  </env_registry>"], len(rows)


def _emit_ledger_tables(sg: RepoSupergraph, q_low: str) -> tuple[list[str], int]:
    sql_rep = run_sql_and_migration_audit(sg.cfg, sorted(sg.py_files.keys()))
    unidx = {f"{fk.table}.{fk.column}" for fk in sql_rep.unindexed_fks}
    owners_map: dict[str, list[str]] = {}
    for p, pf in sorted(sg.py_files.items()):
        for t in pf.db_tables:
            owners_map.setdefault(t, []).append(p)
    rows: list[str] = []
    for tbl, owners in sorted(owners_map.items()):
        callers = sorted({c for o in owners for c, h in sg.blast_radius([o]) if h <= 2 and "test" not in c.lower()})
        fks = sorted(x for x in unidx if x.startswith(f"{tbl}."))
        if _matches(q_low, tbl, *owners, *callers):
            rows.append(f'    <db_table name="{escape(tbl)}" models="{escape(",".join(owners))}" upstream_modules="{escape(",".join(callers[:8]))}" unindexed_fks="{escape(",".join(fks))}"/>')
    return [f'  <database_registry count="{len(rows)}">', *rows, "  </database_registry>"], len(rows)


def _unlinked_be_route_rows(sg: RepoSupergraph, q_low: str) -> list[str]:
    linked = {(c.be_file, c.be_handler) for c in sg.contracts if c.be_file}
    rows: list[str] = []
    for p, pf in sorted(sg.py_files.items()):
        for r in pf.routes:
            if (p, r.handler) not in linked and _matches(q_low, r.path, r.handler, p, r.body_model or ""):
                rows.append(f'    <backend_route method="{r.method}" path="{escape(r.path)}" handler="{escape(p)}:{escape(r.handler)}" body_dto="{escape(r.body_model or "")}"/>')
    return rows


def _emit_ledger_contracts(sg: RepoSupergraph, q_low: str) -> tuple[list[str], int]:
    rows: list[str] = []
    for c in sg.contracts:
        screens = [p for p, _ in sg.blast_radius([c.fe_file]) if sg.digraph.nodes[p].get("role", "").startswith("FE_0")]
        if _matches(q_low, c.fe_fn, c.fe_endpoint, c.fe_file, c.be_file or "", c.be_handler or "", *screens):
            rows.append(f'    <contract_link method="{c.method}" endpoint="{escape(c.fe_endpoint)}" sdk="{escape(c.fe_file)}:{escape(c.fe_fn)}" backend="{escape(c.be_file or "UNMATCHED")}:{escape(c.be_handler or "")}" screens="{escape(",".join(screens[:6]))}"/>')
    rows.extend(_unlinked_be_route_rows(sg, q_low))
    return [f'  <api_and_routes_registry count="{len(rows)}">', *rows[:60], "  </api_and_routes_registry>"], len(rows)


def _emit_ledger_i18n_and_symbols(sg: RepoSupergraph, q_low: str) -> tuple[list[str], int]:
    i_rows = [f'    <i18n_key key="{escape(k)}" used_in="{escape(", ".join(v[:6]))}"/>' for k, v in _collect_key_render_locations(sg).items() if _matches(q_low, k, *v)]
    s_rows: list[str] = []
    for p in sorted(sg.digraph.nodes()):
        for s in sg.unit_symbols(p):
            if (getattr(s, "is_entrypoint", False) or (q_low and q_low in s.name.lower())) and _matches(q_low, s.name, p):
                s_rows.append(f'    <symbol path="{escape(p)}" line="{s.lineno}" kind="{s.kind}" name="{escape(s.name)}" cc="{getattr(s, "complexity", 1)}"/>')
    block = [f'  <i18n_registry count="{len(i_rows)}">', *i_rows[:40], "  </i18n_registry>", f'  <entrypoints_and_symbols count="{len(s_rows)}">', *s_rows[:50], "  </entrypoints_and_symbols>"]
    return block, len(i_rows) + len(s_rows)


def build_cross_stack_ledger(sg: RepoSupergraph, query: str = "") -> tuple[str, list[str]]:
    q_low = query.strip().lower()
    b_env, c_env = _emit_ledger_envs(sg, q_low)
    b_tbl, c_tbl = _emit_ledger_tables(sg, q_low)
    b_api, c_api = _emit_ledger_contracts(sg, q_low)
    b_sym, c_sym = _emit_ledger_i18n_and_symbols(sg, q_low)
    out = [f'<supergraph_ledger filter="{escape(query or "ALL")}" total_records="{c_env + c_tbl + c_api + c_sym}">', *b_env, *b_tbl, *b_api, *b_sym, "</supergraph_ledger>\n"]
    summary = [f"Filter: [bold cyan]{query or 'ALL'}[/bold cyan] · ENVs: [bold]{c_env}[/bold] · DB Tables: [bold]{c_tbl}[/bold] · API/Routes: [bold green]{c_api}[/bold green] · i18n+Symbols: [bold]{c_sym}[/bold]"]
    return "\n".join(out), summary
