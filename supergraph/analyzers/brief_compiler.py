from __future__ import annotations

from collections import deque
from xml.sax.saxutils import escape

from supergraph.analyzers.brick_radar import run_brick_radar
from supergraph.analyzers.domain_i18n import audit_domain_boundaries
from supergraph.analyzers.events_adr import run_async_events_audit
from supergraph.analyzers.flow_tracer import build_atlas_artifacts
from supergraph.analyzers.graph_mri import run_graph_mri
from supergraph.analyzers.i18n_sync import build_i18n_map_xml
from supergraph.analyzers.journey_stripe import run_journey_matrix, scan_jane_street_boundaries
from supergraph.analyzers.model_taint import run_model_xray
from supergraph.analyzers.package_adoption import run_package_adoption
from supergraph.analyzers.security_contracts_v2_audit import run_contracts_v2_audit
from supergraph.analyzers.ux_auditor import run_ux_audit
from supergraph.graph.builder import RepoSupergraph

ROLE_PROTOCOLS: dict[str, str] = {
    "architect": "Role: Principal Architect. Review MRI SPOFs, Louvain alignment, DDD boundaries & Brick Radar. Propose structural improvements and emit surgical <<<FILE / <<<SEARCH / === / >>> patches.",
    "ui-ux": "Role: Staff UI/UX Engineer. Review Journey Happy/Sad paths, WCAG/Async State Triad, Design System adoption (.d.ts props) & i18n map. Emit surgical patches.",
    "feature": "Role: Staff Full-Stack Engineer. Review Process Atlas, Contracts v2 & Async Events to design/implement the vertical slice cleanly from DB/DTO to UI.",
    "qa": "Role: Staff QA & Reliability Engineer. Synthesize targeted pytest/vitest test cases covering every backend HTTPException, Enum state transition, Stripe reliability alert & loose boundary.",
}


def _file_mentions_symbol(sg: RepoSupergraph, rel_p: str, sym_name: str) -> bool:
    if rel_p in sg.py_files and sym_name in sg.py_files[rel_p].calls:
        return True
    if rel_p in sg.ts_files and sym_name in sg.ts_files[rel_p].calls:
        return True
    fp = sg.cfg.root / rel_p
    return fp.is_file() and (sym_name in fp.read_text(encoding="utf-8", errors="ignore"))


def symbolic_blast_radius(sg: RepoSupergraph, seed_path: str, symbol_name: str) -> tuple[list[tuple[str, int]], list[str]]:
    """Google Kythe-style symbol-level upstream blast radius (filters out unrelated file-level importers)."""
    if seed_path not in sg.digraph:
        return [], []
    visited: dict[str, int] = {seed_path: 0}
    queue: deque[tuple[str, int]] = deque([(seed_path, 0)])
    callers: list[tuple[str, int]] = []
    while queue:
        cur, hop = queue.popleft()
        if hop >= 4:
            continue
        for pred in sorted(sg.digraph.predecessors(cur)):
            if pred in visited:
                continue
            if hop == 0 and not _file_mentions_symbol(sg, pred, symbol_name):
                continue
            visited[pred] = hop + 1
            callers.append((pred, hop + 1))
            queue.append((pred, hop + 1))
    tests = sorted(p for p, _ in callers if "test" in p.lower())
    return callers, tests


def _compile_role_sections(sg: RepoSupergraph, role: str, target: str) -> list[str]:
    if role == "architect":
        return [run_graph_mri(sg)[0], audit_domain_boundaries(sg)[0], run_brick_radar(sg)[0]]
    if role == "ui-ux":
        parts = [run_ux_audit(sg)[0], run_package_adoption(sg, sg.cfg.design_system_pkg or None)[0], build_i18n_map_xml(sg)[0]]
        if target:
            parts.insert(0, run_journey_matrix(sg, target)[0])
        return parts
    if role == "feature":
        return [build_atlas_artifacts(sg)[0], run_contracts_v2_audit(sg)[0], run_async_events_audit(sg)[0]]
    # qa role
    parts = [run_model_xray(sg, target or "order")[0]]
    if target:
        parts.append(run_journey_matrix(sg, target)[0])
    b_hits = scan_jane_street_boundaries(sg)
    b_xml = "\n".join(['<qa_boundary_targets>', *(f'  <target file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</target>' for f in b_hits[:15]), "</qa_boundary_targets>"])
    parts.append(b_xml)
    return parts


def build_role_brief_xml(sg: RepoSupergraph, role: str, target: str = "") -> tuple[str, list[str]]:
    """Compile a single self-contained 15-35 KB role dossier XML for web-chat AI or MCP agents."""
    norm_role = role.strip().lower()
    if norm_role not in ROLE_PROTOCOLS:
        avail = ", ".join(sorted(ROLE_PROTOCOLS))
        return f'<supergraph_brief error="Unknown role: {escape(role)}" available="{avail}"/>\n', [f"[red]Unknown role:[/red] {role} ({avail})"]

    sections = _compile_role_sections(sg, norm_role, target)
    proto = escape(ROLE_PROTOCOLS[norm_role])
    out = [
        f'<supergraph_brief role="{norm_role}" target="{escape(target or "repo")}" sections="{len(sections)}">',
        f"  <role_protocol>{proto}</role_protocol>",
        *(f"  {s.strip()}" for s in sections if s.strip()),
        "</supergraph_brief>\n",
    ]
    return "\n".join(out), [f"Compiled [bold cyan]{norm_role}[/bold cyan] AI Brief ({len(sections)} sections) for [bold]{target or 'repo'}[/bold]"]
