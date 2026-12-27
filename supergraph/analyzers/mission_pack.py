from __future__ import annotations

import pathlib
import subprocess
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.ai_scaffolding import build_edit_order_xml, build_invariants_xml
from supergraph.analyzers.baseline import filter_new_regressions
from supergraph.analyzers.budget_packer import extract_error_lines_from_tools
from supergraph.analyzers.clean_code import AuditFinding, run_clean_code_audit
from supergraph.analyzers.external_tools import ToolCheckResult, run_external_checks
from supergraph.emitters.xml_emitter import (
    SliceOptions,
    d1_collaborators,
    emit_audit_xml,
    emit_refactor_plan_xml,
    emit_slice_xml,
)
from supergraph.graph.builder import RepoSupergraph


@dataclass(frozen=True)
class MissionPackOpts:
    hops: int = 2
    budget_kb: int = 65
    mode: str = "smart"


@dataclass
class VerifySuiteResult:
    runner: str
    targets: list[str]
    exit_code: int
    output: str


def build_mission_pack_xml(
    sg: RepoSupergraph,
    label: str,
    seeds: list[str],
    surgical_fns: dict[str, str],
    pack_opts: MissionPackOpts = MissionPackOpts(),
) -> tuple[str, list[str]]:
    """Combine Linters + Refactor Blueprint + 2-Tier Context Slice with 0 finding duplication."""
    depths, used_sdk = sg.slice_subgraph(seeds, forward_hops=pack_opts.hops, reverse_hops=1)
    scope = sorted(depths.keys())

    findings = run_clean_code_audit(sg, scope_paths=set(scope))
    tools = run_external_checks(sg.cfg, sg.py_files, scope)
    audit_xml = emit_audit_xml(sg, findings, tool_checks=tools, scope_label=label)
    plan_xml = emit_refactor_plan_xml(sg, [label], seeds, include_findings=False)
    err_map = extract_error_lines_from_tools(sg, tools)
    reserve = len(audit_xml.encode("utf-8")) + len(plan_xml.encode("utf-8")) + 512
    opts = SliceOptions(
        query=label, seeds=seeds, depths=depths, used_sdk_fns=used_sdk,
        full_code_max_depth=1, budget_kb=pack_opts.budget_kb, ai_brief=True,
        surgical_fns=surgical_fns, include_findings=False,
        mode=pack_opts.mode, error_lines=err_map, reserve_bytes=reserve,
    )
    slice_xml = emit_slice_xml(sg, opts)

    inv_xml = build_invariants_xml(sg, depths, used_sdk)
    order_xml = build_edit_order_xml(sg, list(err_map.keys()) + seeds)
    xml = (
        f'<supergraph_mission_pack target="{escape(label)}" seeds="{len(seeds)}" subgraph_files="{len(depths)}">\n'
        f"{inv_xml}\n{order_xml}\n"
        f"{audit_xml}"
        f"{plan_xml}"
        f"{slice_xml}"
        f"</supergraph_mission_pack>\n"
    )

    errs = sum(1 for f in findings if f.severity == "error")
    warns = sum(1 for f in findings if f.severity == "warn")
    failed_tools = [t.tool for t in tools if t.exit_code != 0]
    tool_status = f"[bold red]FAIL ({', '.join(failed_tools)})[/bold red]" if failed_tools else "[bold green]ALL OK[/bold green]"
    tests = sg.impacted_tests(seeds, extra_nodes=d1_collaborators(sg, depths))

    summary = [
        f"Seeds: [bold]{len(seeds)}[/bold] · Subgraph: [bold]{len(depths)}[/bold] files · REST calls: [bold cyan]{len(used_sdk)}[/bold cyan] · Impacted Tests: [bold green]{len(tests)}[/bold green]",
        f"AST Findings: [bold red]{errs} errors[/bold red], [yellow]{warns} warnings[/yellow] · External Linters: {tool_status}",
    ]
    return xml, summary


def _run_impacted_pytest(root: pathlib.Path, py_tests: list[str]) -> VerifySuiteResult | None:
    pytest_bin = root / ".venv/bin/pytest"
    existing = [t for t in py_tests[:10] if (root / t).is_file()]
    if not existing or not pytest_bin.is_file():
        return None
    res = subprocess.run([str(pytest_bin), *existing, "-q"], cwd=root, capture_output=True, text=True)
    return VerifySuiteResult("pytest_impacted", existing, res.returncode, (res.stdout + res.stderr).strip())


def _run_impacted_vitest(root: pathlib.Path, fe_tests: list[str]) -> VerifySuiteResult | None:
    web_dir = root / "apps/web"
    vitest_bin = web_dir / "node_modules/.bin/vitest"
    rel_tests = [t.replace("apps/web/", "", 1) for t in fe_tests[:8] if (root / t).is_file()]
    if not rel_tests or not vitest_bin.is_file():
        return None
    res = subprocess.run([str(vitest_bin), "run", *rel_tests], cwd=web_dir, capture_output=True, text=True)
    return VerifySuiteResult("vitest_impacted", rel_tests, res.returncode, (res.stdout + res.stderr).strip())


def _collect_test_suites(root: pathlib.Path, all_tests: list[str]) -> list[VerifySuiteResult]:
    py_t = [t for t in all_tests if t.endswith(".py")]
    fe_t = [t for t in all_tests if t.endswith((".ts", ".tsx"))]
    raw = (_run_impacted_pytest(root, py_t), _run_impacted_vitest(root, fe_t))
    return [s for s in raw if s is not None]


def _format_suite_xml(sr: VerifySuiteResult) -> str:
    safe = sr.output.replace("]]>", "]]]]><![CDATA[>")
    return f'    <test_suite runner="{sr.runner}" exit_code="{sr.exit_code}" files="{escape(",".join(sr.targets))}"><![CDATA[\n{safe}\n]]></test_suite>'


def _summarize_verify(scope_len: int, findings: list[AuditFinding], tools: list[ToolCheckResult], suites: list[VerifySuiteResult]) -> tuple[list[str], bool]:
    ast_errs = sum(1 for f in findings if f.severity == "error")
    tool_fails = [t.tool for t in tools if t.exit_code != 0]
    suite_fails = [s.runner for s in suites if s.exit_code != 0]
    all_green = (ast_errs == 0) and not tool_fails and not suite_fails
    verdict = "[bold green]ALL GATES & IMPACTED TESTS PASSED[/bold green]" if all_green else "[bold red]VERIFICATION FAILED[/bold red]"
    summary = [
        f"Verdict: {verdict}",
        f"Checked Files: [bold]{scope_len}[/bold] · New AST Errors: [bold]{ast_errs}[/bold] · Linters Failed: [bold]{len(tool_fails)}[/bold] · Test Suites: [bold]{len(suites)}[/bold] (Failed: {len(suite_fails)})",
    ]
    return summary, all_green


def run_blast_verification(sg: RepoSupergraph, seeds: list[str], label: str, ratchet: bool = True) -> tuple[str, list[str], bool]:
    """Run AST audit + linters + ONLY impacted pytest/vitest suites for fast closed-loop verification."""
    depths, _ = sg.slice_subgraph(seeds, forward_hops=1, reverse_hops=1)
    scope = sorted(depths.keys())
    findings = run_clean_code_audit(sg, scope_paths=set(scope))
    if ratchet:
        findings, _ = filter_new_regressions(sg.cfg.root, findings)

    tools = run_external_checks(sg.cfg, sg.py_files, scope)
    suites = _collect_test_suites(sg.cfg.root, sg.impacted_tests(seeds, extra_nodes=d1_collaborators(sg, depths)))
    audit_body = emit_audit_xml(sg, findings, tool_checks=tools, scope_label=label).strip()
    suite_xml = "\n".join(_format_suite_xml(s) for s in suites)
    full_xml = (
        f'<supergraph_verification target="{escape(label)}" seeds="{len(seeds)}">\n'
        f"  {audit_body}\n"
        f'  <impacted_test_runs count="{len(suites)}">\n{suite_xml}\n  </impacted_test_runs>\n'
        f"</supergraph_verification>\n"
    )
    summary, all_green = _summarize_verify(len(scope), findings, tools, suites)
    return full_xml, summary, all_green

def select_task_ppr_seeds(sg: RepoSupergraph, task_query: str, max_seeds: int = 5) -> list[str]:
    """BM25 (FTS5) + Personalized PageRank: find top relevant modules for a natural-language task."""
    import networkx as nx
    from supergraph.analyzers.contextual_search import search_contextual_bm25

    _, hits = search_contextual_bm25(sg, task_query, limit=10)
    seed_files = list(dict.fromkeys(h.file for h in hits if h.file in sg.digraph))[:4]
    if not seed_files:
        return []
    pers = {n: (1.0 / len(seed_files) if n in seed_files else 0.0) for n in sg.digraph.nodes()}
    try:
        pr = nx.pagerank(sg.digraph.to_undirected(), alpha=0.85, personalization=pers)
        ranked = [p for p, _ in sorted(pr.items(), key=lambda x: x[1], reverse=True) if "test" not in p.lower()]
        return ranked[:max_seeds]
    except Exception:
        return seed_files[:max_seeds]
