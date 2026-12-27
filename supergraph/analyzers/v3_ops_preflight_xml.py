from __future__ import annotations
import json
import subprocess
from xml.sax.saxutils import escape
from supergraph.analyzers.ai_scaffolding import build_delta_xml, build_edit_order_xml, build_invariants_xml
from supergraph.analyzers.baseline import BASELINE_FILENAME, capture_topology_metrics, filter_new_regressions
from supergraph.analyzers.mission_pack import run_blast_verification
from supergraph.analyzers.sql_auditor import run_sql_and_migration_audit
from supergraph.analyzers.domain_i18n import audit_domain_boundaries
from supergraph.analyzers.graph_mri import compute_dominator_spofs, evaluate_fitness_functions
from supergraph.analyzers.security_contracts import run_security_audit
from supergraph.graph.builder import RepoSupergraph, pure_python_pagerank
from supergraph.workspace import git_dirty_nodes

PURE_ATOMIC_ROLES = frozenset({"FE_00_Quark", "FE_00_Skeleton", "FE_01_Atom", "FE_02_Molecule"})

FORBIDDEN_ATOMIC_DEPS = frozenset({"FE_Store", "FE_SDK"})

def _check_atomic_purity(sg: RepoSupergraph) -> list[str]:
    out: list[str] = []
    for u, v, d in sg.digraph.edges(data=True):
        if d.get("kind") == "import" and sg.digraph.nodes[u].get("role") in PURE_ATOMIC_ROLES and sg.digraph.nodes[v].get("role") in FORBIDDEN_ATOMIC_DEPS:
            out.append(f"{u} -> {v}")
    return sorted(out)

def _compare_hub_entry(p: str, cur_m: dict, prev_m: dict) -> list[str]:
    diffs: list[str] = []
    if cur_m["ce"] - prev_m.get("ce", 0) >= 3:
        diffs.append(f"Hub coupling spike on {p}: Ce {prev_m['ce']} -> {cur_m['ce']}")
    if cur_m["max_cc"] - prev_m.get("max_cc", 1) >= 3:
        diffs.append(f"Complexity spike on {p}: max_cc {prev_m.get('max_cc', 1)} -> {cur_m['max_cc']}")
    if cur_m["props"] - prev_m.get("props", 0) >= 4:
        diffs.append(f"React Props bloat on {p}: {prev_m.get('props', 0)} -> {cur_m['props']} props")
    return diffs

def _compare_topology(prev: dict, cur: dict) -> list[str]:
    drifts = [f"Circular dependencies increased: {prev.get('cycles', 0)} -> {cur['cycles']}"] if cur["cycles"] > prev.get("cycles", 0) else []
    prev_hubs = prev.get("hubs", {})
    for p, m in cur["hubs"].items():
        if p in prev_hubs:
            drifts.extend(_compare_hub_entry(p, m, prev_hubs[p]))
    return drifts

def run_arch_drift(sg: RepoSupergraph, save_snapshot: bool = False) -> tuple[str, list[str]]:
    """Compare live topology against .supergraph-baseline.json & check Atomic Design purity."""
    base_path = sg.cfg.root / BASELINE_FILENAME
    raw_base = json.loads(base_path.read_text(encoding="utf-8")) if base_path.is_file() else {"schema": "3.0.0", "fingerprints": {}}
    prev_topo = raw_base.get("topology")
    cur_topo = capture_topology_metrics(sg)
    drifts = _compare_topology(prev_topo, cur_topo) if prev_topo else []
    atomic = _check_atomic_purity(sg)

    if save_snapshot:
        raw_base["topology"] = cur_topo
        base_path.write_text(json.dumps(raw_base, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    out = [f'<supergraph_drift baseline="{BASELINE_FILENAME}" snapshot_saved="{str(save_snapshot).lower()}" has_previous="{str(prev_topo is not None).lower()}" drifts="{len(drifts)}" atomic_violations="{len(atomic)}">']
    out.extend(f"  <metric_drift>{escape(d)}</metric_drift>" for d in drifts)
    out.extend(f"  <atomic_purity_violation>{escape(a)}</atomic_purity_violation>" for a in atomic)
    out.append("</supergraph_drift>\n")
    tag = " [bold green](saved to .supergraph-baseline.json)[/bold green]" if save_snapshot else ""
    return "\n".join(out), [f"Metric Drifts: [bold yellow]{len(drifts)}[/bold yellow] · Atomic Purity Violations: [bold red]{len(atomic)}[/bold red]{tag}"]

def _select_preflight_seeds(sg: RepoSupergraph) -> tuple[list[str], str]:
    dirty = git_dirty_nodes(sg)
    if dirty:
        return dirty, "git-dirty"
    res = subprocess.run(["git", "diff", "--name-only", "HEAD~1..HEAD"], cwd=sg.cfg.root, capture_output=True, text=True)
    last_commit = sorted({ln.strip() for ln in res.stdout.splitlines() if ln.strip() in sg.digraph})
    if last_commit:
        return last_commit, "last-commit"
    top_hubs = [p for p, _ in sorted(pure_python_pagerank(sg.digraph).items(), key=lambda x: x[1], reverse=True)[:6]]
    return top_hubs, "top-architectural-hubs"

def build_preflight_xml(sg: RepoSupergraph) -> tuple[str, list[str], bool]:
    """Flight-Readiness Gate: Verify + Drift + SQL + AppSec + DDD Boundaries + Stacked Edit Order."""
    seeds, seed_source = _select_preflight_seeds(sg)
    _, _, verify_ok = run_blast_verification(sg, seeds, "preflight", ratchet=True)
    drift_xml, _ = run_arch_drift(sg, save_snapshot=False)
    sql_rep = run_sql_and_migration_audit(sg.cfg, sorted(sg.py_files.keys()))
    _, _, sec_crit = run_security_audit(sg)
    _, _, ddd_viols = audit_domain_boundaries(sg)
    blast_callers = len(sg.blast_radius(seeds))
    spof_set = {p for p, _ in compute_dominator_spofs(sg)}
    fit_viols = evaluate_fitness_functions(sg)
    risk = "CRITICAL" if (set(seeds) & spof_set) else ("LOW" if blast_callers <= 5 else ("MEDIUM" if blast_callers <= 18 else "HIGH"))
    go_ok = verify_ok and sec_crit == 0 and ddd_viols == 0 and not fit_viols and not sql_rep.missing_migrations and 'atomic_violations="0"' in drift_xml
    verdict = "GO_FOR_DEPLOY" if go_ok else "NO_GO_BLOCKED"

    out = [
        f'<supergraph_preflight verdict="{verdict}" seed_source="{seed_source}" risk="{risk}" seed_files="{len(seeds)}" blast_callers="{blast_callers}" sec_critical_high="{sec_crit}" ddd_violations="{ddd_viols}" fitness_violations="{len(fit_viols)}" unindexed_fks="{len(sql_rep.unindexed_fks)}">',
        build_edit_order_xml(sg, seeds),
        f"  {drift_xml.strip()}",
        "</supergraph_preflight>\n",
    ]
    badge = "[bold green]GO FOR DEPLOY[/bold green]" if go_ok else "[bold red]NO-GO (CHECKS BLOCKED)[/bold red]"
    summary = [f"Flight Readiness: {badge} [dim](scope={seed_source})[/dim] · Blast Risk: [bold gold1]{risk}[/bold gold1] ({blast_callers} callers) · Sec Crit/High: [bold]{sec_crit}[/bold] · DDD Violations: [bold]{ddd_viols}[/bold]"]
    return "\n".join(out), summary, go_ok
