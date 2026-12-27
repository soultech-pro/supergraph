from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.refactor_advisor import build_file_refactor_blueprint
from supergraph.graph.builder import RepoSupergraph
from supergraph.parsers.contract_linker import audit_env_and_i18n

UI_VIEW_ROLES = frozenset({"FE_01_Atom", "FE_02_Molecule", "FE_03_Organism", "FE_04_Template", "FE_05_Screen"})
ORM_DIRECT_CALLS = frozenset({"execute", "scalars", "scalar", "add", "commit", "query"})
STUB_STATEMENTS = frozenset({"pass", "...", "raise NotImplementedError", "raise NotImplementedError()", "return None"})


@dataclass(frozen=True)
class BrickIssue:
    category: str
    kind: str
    target: str
    detail: str


def _collect_inventory_by_role(sg: RepoSupergraph) -> list[tuple[str, int, int, float]]:
    by_role: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for p in sorted(sg.digraph.nodes()):
        role = sg.digraph.nodes[p].get("role", "Asset")
        lines = sg.digraph.nodes[p].get("lines", 0)
        if "Test" in role:
            by_role[role].append((lines, 100.0))
        elif p in sg.py_files or p in sg.ts_files or p in sg.go_files:
            by_role[role].append((lines, build_file_refactor_blueprint(sg, p).maintainability_index))
    return [(r, len(it), sum(x[0] for x in it), round(sum(x[1] for x in it) / len(it), 1)) for r, it in sorted(by_role.items())]


def _missing_fe_and_hub_bricks(sg: RepoSupergraph) -> list[BrickIssue]:
    out = [
        BrickIssue("missing", "MISSING_FE_SDK_BRICK", p, f"{tf.role} performs {len(tf.http_calls)} direct HTTP call(s); extract typed FE_SDK brick")
        for p, tf in sorted(sg.ts_files.items()) if tf.role in UI_VIEW_ROLES and tf.http_calls
    ]
    for p in sorted(sg.digraph.nodes()):
        ca = sg.digraph.in_degree(p)
        if ca >= 5 and not sg.impacted_tests([p]):
            out.append(BrickIssue("missing", "MISSING_VERIFICATION_TEST_BRICK", p, f"Core architectural hub (Ca={ca} callers) has 0 reachable tests"))
    return out


def _missing_be_bricks(sg: RepoSupergraph) -> list[BrickIssue]:
    out: list[BrickIssue] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role == "BE_Router" and (pf.db_tables or (set(pf.calls) & ORM_DIRECT_CALLS)):
            out.append(BrickIssue("missing", "MISSING_BE_USECASE_OR_REPO", p, "Router accesses DB/ORM directly; extract BE_UseCase / BE_Repository brick"))
        for r in pf.routes:
            if r.method in ("POST", "PUT", "PATCH") and not r.body_model:
                out.append(BrickIssue("missing", "MISSING_REQUEST_DTO_BRICK", f"{p}:{r.lineno}", f"{r.method} {r.path} ({r.handler}) lacks typed Pydantic body DTO"))
    return out


def _is_command_registry_file(sg: RepoSupergraph, path: str) -> bool:
    if path.endswith("mcp_server.py"):
        return True
    syms = sg.unit_symbols(path)
    ep_cnt = sum(1 for s in syms if getattr(s, "is_entrypoint", False))
    return ep_cnt >= 3


def _detect_cracked_monoliths(sg: RepoSupergraph) -> list[BrickIssue]:
    out: list[BrickIssue] = []
    for p in sorted(sg.digraph.nodes()):
        lines = sg.digraph.nodes[p].get("lines", 0)
        role = sg.digraph.nodes[p].get("role", "")
        if lines < 175 or "Test" in role or _is_command_registry_file(sg, p):
            continue
        clusters = compute_split_clusters(sg, p)
        bp = build_file_refactor_blueprint(sg, p)
        if len(clusters) >= 2 and bp.maintainability_index < 26.0:
            out.append(BrickIssue("shattered", "CRACKED_MONOLITH_BRICK", p, f"{lines}L, LCOM4={len(clusters)} disjoint clusters, MI={bp.maintainability_index}; split via `sg task-split {p}`"))
    return out


def _detect_scattered_shotgun(sg: RepoSupergraph) -> list[BrickIssue]:
    env_info, _ = audit_env_and_i18n(sg.cfg, list(sg.ts_files.values()), list(sg.py_files.values()), list(sg.go_files.values()))
    out: list[BrickIssue] = []
    for ev, locs in sorted(env_info["usages"].items()):
        distinct = sorted({loc.split(":")[0] for loc in locs})
        if len(distinct) >= 3:
            out.append(BrickIssue("shattered", "SHOTGUN_SCATTERED_ENV", ev, f"ENV '{ev}' read across {len(distinct)} files ({', '.join(distinct[:4])}); centralize in config brick"))
    return out


def _is_hollow_py_symbol(lines: list[str], sym) -> bool:
    if sym.is_protocol or sym.kind == "class":
        return False
    body = [ln.strip() for ln in lines[sym.lineno:sym.end_lineno] if ln.strip() and not ln.strip().startswith(("#", '"""', "'''"))]
    return len(body) == 1 and body[0] in STUB_STATEMENTS


def _detect_hollow_stubs(sg: RepoSupergraph) -> list[BrickIssue]:
    out: list[BrickIssue] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role != "BE_Test":
            lines = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines()
            out.extend(BrickIssue("shattered", "HOLLOW_STUB_FUNCTION", f"{p}:{s.lineno}", f"Symbol '{s.name}' is an unimplemented hollow stub") for s in pf.symbols if _is_hollow_py_symbol(lines, s))
    out.extend(BrickIssue("shattered", "DEAD_UNCONNECTED_BRICK", f"{p}:{ln}", f"Exported symbol '{sym}' has 0 callers") for p, sym, ln in sg.find_dead_ts_exports()[:15])
    return out


def run_brick_radar(sg: RepoSupergraph) -> tuple[str, list[str]]:
    """Architectural Brick Radar: Inventory (Have), Missing Bricks (Gaps) & Shattered/Cracked/Hollow Bricks."""
    inventory = _collect_inventory_by_role(sg)
    missing = _missing_fe_and_hub_bricks(sg) + _missing_be_bricks(sg)
    shattered = _detect_cracked_monoliths(sg) + _detect_scattered_shotgun(sg) + _detect_hollow_stubs(sg)

    out = [f'<supergraph_bricks roles="{len(inventory)}" missing_bricks="{len(missing)}" shattered_or_cracked="{len(shattered)}">', "  <bricks_inventory>"]
    out.extend(f'    <role_group role="{escape(r)}" count="{c}" total_lines="{tl}" avg_mi="{mi}"/>' for r, c, tl, mi in inventory)
    out.extend(["  </bricks_inventory>", f'  <missing_bricks count="{len(missing)}">'])
    out.extend(f'    <missing kind="{m.kind}" target="{escape(m.target)}">{escape(m.detail)}</missing>' for m in missing[:35])
    out.extend(["  </missing_bricks>", f'  <shattered_and_cracked_bricks count="{len(shattered)}">'])
    out.extend(f'    <shattered kind="{s.kind}" target="{escape(s.target)}">{escape(s.detail)}</shattered>' for s in shattered[:40])
    out.extend(["  </shattered_and_cracked_bricks>", "</supergraph_bricks>\n"])

    m_col, s_col = ("yellow" if missing else "green"), ("yellow" if shattered else "green")
    summary = [f"Inventory Roles: [bold cyan]{len(inventory)}[/bold cyan] ({sg.digraph.number_of_nodes()} modules) · Missing Bricks: [bold {m_col}]{len(missing)}[/bold {m_col}] · Cracked/Hollow: [bold {s_col}]{len(shattered)}[/bold {s_col}]"]
    return "\n".join(out), summary
