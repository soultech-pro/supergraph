from __future__ import annotations

import pathlib
from mcp.server.fastmcp import FastMCP

from supergraph.analyzers.baseline import filter_new_regressions
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.codemod import run_ast_codemod
from supergraph.analyzers.contextual_search import emit_search_evidence_xml, search_contextual_bm25
from supergraph.analyzers.external_tools import run_external_checks
from supergraph.analyzers.fix_pack import build_fix_pack_xml
from supergraph.analyzers.flow_tracer import build_atlas_artifacts, build_flow_artifacts
from supergraph.analyzers.domain_i18n import audit_domain_boundaries, audit_subdomain_i18n
from supergraph.analyzers.security_contracts import run_contracts_v2_audit, run_security_audit
from supergraph.analyzers.brick_radar import run_brick_radar
from supergraph.analyzers.graph_mri import run_graph_mri
from supergraph.analyzers.harvester import harvest_donor_atlas, harvest_transplant_passport
from supergraph.analyzers.infra_graph import run_infra_audit
from supergraph.analyzers.brief_compiler import build_role_brief_xml
from supergraph.analyzers.events_adr import run_async_events_audit
from supergraph.analyzers.journey_stripe import run_journey_matrix
from supergraph.analyzers.model_taint import run_model_xray
from supergraph.analyzers.lego_ops import run_lego_swap, run_lego_unify
from supergraph.analyzers.what_if_weight import run_weight_budget, run_what_if
from supergraph.analyzers.brick_spec import build_brick_spec_xml
from supergraph.analyzers.ledger_hub import build_cross_stack_ledger
from supergraph.analyzers.package_adoption import run_package_adoption
from supergraph.analyzers.ux_auditor import run_ux_audit
from supergraph.analyzers.v3_ops import build_handoff_xml, build_preflight_xml, run_arch_drift
from supergraph.analyzers.sql_auditor import emit_sql_audit_xml, run_sql_and_migration_audit
from supergraph.emitters.xml_emitter import (
    SliceOptions,
    emit_audit_xml,
    emit_refactor_plan_xml,
    emit_repo_map_xml,
    emit_slice_xml,
    emit_symbol_xml,
)
from supergraph.analyzers.brick_scaffolder import ScaffoldRequest, run_brick_scaffolder
from supergraph.analyzers.monolith_splitter import SplitRequest, run_monolith_split
from supergraph.analyzers.semantic_review import build_semantic_review_xml
from supergraph.graph.hot_graph import emit_hot_status_xml, get_hot_supergraph

mcp = FastMCP("supergraph")


@mcp.tool()
def sg_map(root: str = ".") -> str:
    """Return full-repo architecture XML map (Martin hubs, DB models, REST contracts, ENV, dead exports)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return emit_repo_map_xml(sg)


@mcp.tool()
def sg_ctx(targets: list[str], root: str = ".", budget_kb: int = 55, hops: int = 3) -> str:
    """Build 2-tier surgical XML slice (full focus code + AST skeletons + REST contracts + tests to run)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    seeds: list[str] = []
    surgical: dict[str, str] = {}
    for raw in targets:
        if ":" in raw:
            fp, fn = raw.split(":", 1)
            for m in sg.resolve_query_targets(fp):
                seeds.append(m)
                surgical[m] = fn
        else:
            seeds.extend(sg.resolve_query_targets(raw))
    seeds = sorted(set(seeds))
    if not seeds:
        return f'<error message="No targets matched: {targets}"/>'
    depths, used_sdk = sg.slice_subgraph(seeds, forward_hops=hops, reverse_hops=1)
    opts = SliceOptions(query="+".join(targets), seeds=seeds, depths=depths, used_sdk_fns=used_sdk, budget_kb=budget_kb, surgical_fns=surgical)
    return emit_slice_xml(sg, opts)


@mcp.tool()
def sg_sym(name: str, root: str = ".") -> str:
    """Semantic symbol trace separating definitions, imports, call sites, ENV usages, REST & DB models."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return emit_symbol_xml(sg, name)


@mcp.tool()
def sg_plan(targets: list[str], root: str = ".") -> str:
    """Deterministic refactoring blueprint: React props matrix, hook state clusters, LCOM4 class splits & tests."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    seeds = sorted({m for t in targets for m in sg.resolve_query_targets(t)})
    return emit_refactor_plan_xml(sg, targets, seeds) if seeds else '<error message="No targets matched"/>'


@mcp.tool()
def sg_gate(root: str = ".", ratchet: bool = True) -> str:
    """Run Clean Code AST audit + Ruff + Vulture + tsc/go vet (filters against .supergraph-baseline.json if ratchet=True)."""
    p_root = pathlib.Path(root)
    sg = get_hot_supergraph(p_root)[0]
    findings = run_clean_code_audit(sg)
    if ratchet:
        findings, _ = filter_new_regressions(sg.cfg.root, findings)
    tools = run_external_checks(sg.cfg, sg.py_files)
    return emit_audit_xml(sg, findings, tool_checks=tools, scope_label="mcp-gate")


@mcp.tool()
def sg_sql_audit(root: str = ".") -> str:
    """Audit SQLAlchemy ORM models against Alembic migrations and detect unindexed ForeignKey columns."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return emit_sql_audit_xml(run_sql_and_migration_audit(sg.cfg, sorted(sg.py_files.keys())))


@mcp.tool()
def sg_codemod_preview(lang: str, pattern: str, rewrite: str = "", root: str = ".", subpath: str = ".") -> str:
    """Preview structural AST search/replace matches via Rust ast-grep without modifying disk."""
    return run_ast_codemod(pathlib.Path(root), lang=lang, pattern=pattern, rewrite=(rewrite or None), subpath=subpath, apply=False)



@mcp.tool()
def sg_search(query: str, root: str = ".", limit: int = 8) -> str:
    """Zero-AI Contextual Retrieval via SQLite FTS5 Okapi BM25 over CST chunks with provenance, docstrings & state/DB mutations."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    rev, hits = search_contextual_bm25(sg, query, limit=limit)
    return emit_search_evidence_xml(query, rev, hits)



@mcp.tool()
def sg_fix_pack(root: str = ".", log_text: str = "") -> str:
    """Build minimal 8-18 KB bug-fix XML packet from ruff/tsc/go vet or a pasted traceback."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    xml_text, _ = build_fix_pack_xml(sg, log_text=(log_text or None))
    return xml_text



@mcp.tool()
def sg_flow(target: str, root: str = ".", hops: int = 3) -> str:
    """Trace End-to-End Client/Process Journey (UI -> SDK -> Router -> Service -> DB + Mermaid sequenceDiagram)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    seeds = sg.resolve_query_targets(target)
    if not seeds:
        return f'<error message="No target matched: {target}"/>'
    xml_text = build_flow_artifacts(sg, seeds, target, hops=hops, raw_targets=[target]).xml_text
    return xml_text


@mcp.tool()
def sg_atlas(root: str = ".") -> str:
    """Return Whole-App Capability & Process Atlas (all entrypoints -> endpoints -> DB + orphan routes)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return build_atlas_artifacts(sg)[0]


@mcp.tool()
def sg_handoff(root: str = ".", note: str = "") -> str:
    """Build compact session handoff XML (git delta, modified skeletons, invariants, new regressions)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return build_handoff_xml(sg, note=note)[0]


@mcp.tool()
def sg_drift(root: str = ".") -> str:
    """Check architectural drift against .supergraph-arch.json & Atomic Design state/SDK purity."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return run_arch_drift(sg, save_snapshot=False)[0]



@mcp.tool()
def sg_boundaries(root: str = ".") -> str:
    """Audit DDD subdomain facade encapsulation & cross-package coupling matrix."""
    return audit_domain_boundaries(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_i18n(root: str = ".") -> str:
    """Audit subdomain multilingual locale parity, cross-domain leaks & unused keys."""
    return audit_subdomain_i18n(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_sec(root: str = ".") -> str:
    """Run polyglot AppSec audit (unprotected mutating routes, DTO secret leaks, SQLi, shell=True, XSS, CORS)."""
    return run_security_audit(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_contracts(root: str = ".") -> str:
    """Run bidirectional contract audit (Request/Response DTO field parity & HTTP error paths)."""
    return run_contracts_v2_audit(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_ux(root: str = ".") -> str:
    """Run deterministic UI/UX & WCAG 2.2 AA AST audit (Async State Triad, a11y, Screen Cognitive Load)."""
    return run_ux_audit(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_preflight(root: str = ".") -> str:
    """Run Flight-Readiness Gate (Verify + Drift + SQL + AppSec + DDD Boundaries + Stacked Edit Order)."""
    return build_preflight_xml(get_hot_supergraph(pathlib.Path(root))[0])[0]



@mcp.tool()
def sg_bricks(root: str = ".") -> str:
    """Run Architectural Brick Radar: Inventory (Have), Missing Bricks (SDK/Service/DTO/Tests) & Cracked/Hollow Bricks."""
    return run_brick_radar(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_adoption(package: str = "auto", root: str = ".") -> str:
    """Measure capability utilization of Astryx / NPM / Python / Go packages, .d.ts contracts & Shadow-Brick reinventions."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return run_package_adoption(sg, None if package == "auto" else package)[0]


@mcp.tool()
def sg_ledger(query: str = "", root: str = ".") -> str:
    """Query Unified Cross-Stack Entity Ledger (ENV <-> DB <-> Routes/DTOs <-> SDK <-> Screens <-> i18n)."""
    return build_cross_stack_ledger(get_hot_supergraph(pathlib.Path(root))[0], query=query)[0]


@mcp.tool()
def sg_spec(target: str, goal: str = "", root: str = ".") -> str:
    """Generate 12-25 KB AI Brick Technical Passport (diagnosis + golden exemplar + .d.ts/DTO contracts + numbered code)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    seeds = sg.resolve_query_targets(target)
    return build_brick_spec_xml(sg, seeds[0], goal=goal)[0] if seeds else f'<error message="No brick matched: {target}"/>'



@mcp.tool()
def sg_hot_status(root: str = ".") -> str:
    """Inspect in-memory Hot-Graph cache status, latency_ms, RAM hits & incremental sync counters."""
    return emit_hot_status_xml(pathlib.Path(root))


@mcp.tool()
def sg_review(base_ref: str = "auto", root: str = ".") -> str:
    """Run AST Semantic PR Review against git base_ref (breaking symbols/DTOs/routes, CC spikes & blast radius)."""
    return build_semantic_review_xml(get_hot_supergraph(pathlib.Path(root))[0], base_ref=base_ref)[0]


@mcp.tool()
def sg_scaffold(kind: str, name: str, domain: str = "core", apply: bool = False, root: str = ".") -> str:
    """Preview or generate vertical feature slices / atomic bricks (feature, be-slice, fe-screen, fe-sdk, go-pkg)."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    return run_brick_scaffolder(sg, ScaffoldRequest(kind=kind, name=name, domain=domain, apply=apply))[0]


@mcp.tool()
def sg_split(target: str, cluster_idx: int = 2, apply: bool = False, root: str = ".") -> str:
    """Preview or apply automated LCOM4 monolith decomposition with re-exports & blast verification."""
    sg = get_hot_supergraph(pathlib.Path(root))[0]
    seeds = sg.resolve_query_targets(target)
    return run_monolith_split(sg, SplitRequest(rel_path=seeds[0], cluster_idx=cluster_idx, apply=apply))[0] if seeds else f'<error message="No target: {target}"/>'



@mcp.tool()
def sg_mri(root: str = ".") -> str:
    """Run Architecture MRI (Dominator SPOFs, Betweenness Bridges, Louvain Alignment & Martin Main Sequence)."""
    return run_graph_mri(get_hot_supergraph(pathlib.Path(root))[0])[0]



@mcp.tool()
def sg_infra(root: str = ".") -> str:
    """Audit Docker/Compose runtime topology, 3-tier ENV parity & Dockerfile production hardening."""
    return run_infra_audit(get_hot_supergraph(pathlib.Path(root))[0])[0]



@mcp.tool()
def sg_harvest(repo: str, target: str = "", root: str = ".") -> str:
    """Harvest clean bricks from a GitHub/local donor repo (atlas or Transplant Passport adapted to local stack)."""
    if not target:
        return harvest_donor_atlas(repo)[0]
    return harvest_transplant_passport(get_hot_supergraph(pathlib.Path(root))[0], repo, target)[0]


@mcp.tool()
def sg_lego_unify(root: str = ".") -> str:
    """Find structurally similar bricks across different domains/folders for unification."""
    return run_lego_unify(get_hot_supergraph(pathlib.Path(root))[0])[0]


@mcp.tool()
def sg_lego_swap(contract_name: str, root: str = ".") -> str:
    """List all concrete classes/adapters implementing a Python Protocol/ABC or TS interface."""
    return run_lego_swap(get_hot_supergraph(pathlib.Path(root))[0], contract_name)[0]



@mcp.tool()
def sg_what_if(action: str, arg1: str, arg2: str = "", root: str = ".") -> str:
    """In-memory refactoring simulator (cut <src> <dst> | drop <node>) on Hot-Graph."""
    return run_what_if(get_hot_supergraph(pathlib.Path(root))[0], action, arg1, arg2)[0]


@mcp.tool()
def sg_weight(target: str = "", root: str = ".") -> str:
    """Compute transitive import weight (modules, LOC, external packages) for entrypoints/screens."""
    return run_weight_budget(get_hot_supergraph(pathlib.Path(root))[0], target=target)[0]


@mcp.tool()
def sg_events(root: str = ".") -> str:
    """Audit async event/queue producers & consumers (Celery, Kafka, Redis, WebSockets)."""
    return run_async_events_audit(get_hot_supergraph(pathlib.Path(root))[0])[0]



@mcp.tool()
def sg_model(entity: str, root: str = ".") -> str:
    """Entity Lifecycle X-Ray: DB/DTO schema, Enum State Machine Drift (BE <-> FE) & Meta Pysa PII/Taint."""
    return run_model_xray(get_hot_supergraph(pathlib.Path(root))[0], entity)[0]


@mcp.tool()
def sg_journey(target: str, root: str = ".") -> str:
    """Happy Path + Sad Path Matrix: Flow + HTTP Error Codes + UX Triad + Events + Stripe Reliability."""
    return run_journey_matrix(get_hot_supergraph(pathlib.Path(root))[0], target)[0]


@mcp.tool()
def sg_brief(role: str = "architect", target: str = "", root: str = ".") -> str:
    """Compile a single self-contained role dossier XML (architect | ui-ux | feature | qa) for AI agents."""
    return build_role_brief_xml(get_hot_supergraph(pathlib.Path(root))[0], role=role, target=target)[0]


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")
