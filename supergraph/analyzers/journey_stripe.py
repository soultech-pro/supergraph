from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.events_adr import run_async_events_audit
from supergraph.analyzers.flow_tracer import build_flow_artifacts
from supergraph.analyzers.security_contracts_v2_audit import run_contracts_v2_audit
from supergraph.analyzers.ux_auditor import run_ux_audit
from supergraph.graph.builder import RepoSupergraph

CRITICAL_IDEMPOTENCY_DOMAINS = ("payment", "billing", "order", "charge", "checkout", "wallet")
_USE_EFFECT_RE = re.compile(r"useEffect\s*\(\s*\(\)\s*=>\s*\{([^}]{1,900})\}", re.MULTILINE)
_TS_ANY_RE = re.compile(r"(?::\s*any\b|\bas\s+any\b)")


@dataclass(frozen=True)
class ReliabilityFinding:
    severity: str
    rule: str
    file: str
    line: int
    detail: str


def _has_http_call(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            txt = ast.unparse(sub.func)
            if any(h in txt for h in ("requests.", "httpx.", "aiohttp.")):
                return True
    return False


def _scan_py_tx_io(rel_p: str, tree: ast.AST) -> list[ReliabilityFinding]:
    out: list[ReliabilityFinding] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)) and any("begin(" in ast.unparse(it.context_expr) for it in node.items):
            if _has_http_call(node):
                out.append(ReliabilityFinding("high", "IO_INSIDE_DB_TX", rel_p, node.lineno, "External HTTP call inside DB transaction block holds DB locks"))
    return out


def _scan_py_idempotency(rel_p: str, pf, tree: ast.AST) -> list[ReliabilityFinding]:
    fn_by_name = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out: list[ReliabilityFinding] = []
    for r in pf.routes:
        is_crit = r.method == "POST" and any(d in r.path.lower() or d in rel_p.lower() for d in CRITICAL_IDEMPOTENCY_DOMAINS)
        fn_node = fn_by_name.get(r.handler) if is_crit else None
        if fn_node and "idempotency" not in ast.unparse(fn_node).lower():
            out.append(ReliabilityFinding("warn", "MISSING_IDEMPOTENCY_KEY", rel_p, r.lineno, f"Critical mutation POST {r.path} lacks Idempotency-Key guard"))
    return out


def _scan_py_stripe_file(rel_p: str, pf, tree: ast.AST) -> list[ReliabilityFinding]:
    return _scan_py_tx_io(rel_p, tree) + _scan_py_idempotency(rel_p, pf, tree)


def scan_stripe_reliability(sg: RepoSupergraph) -> list[ReliabilityFinding]:
    """Stripe Production Reliability: IO inside DB TX, missing Idempotency-Key & React useEffect race conditions."""
    out: list[ReliabilityFinding] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role != "BE_Test" and not pf.syntax_error:
            tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
            out.extend(_scan_py_stripe_file(p, pf, tree))
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role == "FE_Test":
            continue
        src = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")
        for m in _USE_EFFECT_RE.finditer(src):
            body = m.group(1)
            if any(t in body for t in ("fetch(", "apiClient.", "async ")) and not any(c in body for c in ("AbortController", "signal", "cancelled", "canceled", "ignore")):
                ln = src[:m.start()].count("\n") + 1
                out.append(ReliabilityFinding("warn", "REACT_USEEFFECT_RACE", p, ln, "Async fetch inside useEffect lacks AbortController/cancellation guard"))
    return out


def _scan_py_loose_any(sg: RepoSupergraph, p: str) -> list[ReliabilityFinding]:
    tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
    out: list[ReliabilityFinding] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            sig = ast.unparse(node.args)
            if "dict[str, Any]" in sig or ": Any" in sig:
                out.append(ReliabilityFinding("info", "LOOSE_BOUNDARY_ANY", p, node.lineno, f"Public function '{node.name}' accepts loose Any/dict[str, Any]; prefer typed DTO"))
    return out


def _scan_ts_loose_any(sg: RepoSupergraph, p: str) -> list[ReliabilityFinding]:
    lines = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines()
    return [ReliabilityFinding("info", "LOOSE_BOUNDARY_ANY", p, idx, "TypeScript 'any' weakens boundary contract") for idx, ln in enumerate(lines, 1) if _TS_ANY_RE.search(ln)]


def scan_jane_street_boundaries(sg: RepoSupergraph, scope: set[str] | None = None) -> list[ReliabilityFinding]:
    """Jane Street 'Parse, Don't Validate': detect loose Any / dict[str, Any] / TS any on public boundaries."""
    out: list[ReliabilityFinding] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role != "BE_Test" and not pf.syntax_error and (not scope or p in scope):
            out.extend(_scan_py_loose_any(sg, p))
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role != "FE_Test" and (not scope or p in scope):
            out.extend(_scan_ts_loose_any(sg, p))
    return out[:30]


def run_journey_matrix(sg: RepoSupergraph, target: str) -> tuple[str, list[str]]:
    """Happy Path + Sad Path Journey Matrix: Flow + Contracts error codes + UX states + Async events + Stripe reliability."""
    seeds = sg.resolve_query_targets(target)
    if not seeds:
        return f'<supergraph_journey target="{escape(target)}" error="Target not found"/>\n', [f"[red]Target not found:[/red] {target}"]

    fb = build_flow_artifacts(sg, seeds[:2], target, hops=3, raw_targets=[target])
    scope = set(fb.depths.keys())
    stripe_hits = [f for f in scan_stripe_reliability(sg) if f.file in scope]
    boundary_hits = scan_jane_street_boundaries(sg, scope=scope)
    ux_xml, _, ux_cnt = run_ux_audit(sg)
    con_xml, _, con_drifts = run_contracts_v2_audit(sg)
    ev_xml, _ = run_async_events_audit(sg)

    out = [
        f'<supergraph_journey target="{escape(target)}" nodes="{len(scope)}" stripe_alerts="{len(stripe_hits)}" boundary_any="{len(boundary_hits)}" ux_alerts="{ux_cnt}" contract_drifts="{con_drifts}">',
        "  <happy_and_sad_path_protocol>Verify loading/error/empty UX triad, handle all backend be_error_codes, fix IO_INSIDE_DB_TX / REACT_USEEFFECT_RACE / MISSING_IDEMPOTENCY_KEY.</happy_and_sad_path_protocol>",
        "  <stripe_reliability>",
        *(f'    <finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</finding>' for f in stripe_hits),
        "  </stripe_reliability>",
        "  <boundary_typing>",
        *(f'    <finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</finding>' for f in boundary_hits[:15]),
        "  </boundary_typing>",
        f"  {fb.xml_text.strip()}",
        f"  {con_xml.strip()}",
        f"  {ux_xml.strip()}",
        f"  {ev_xml.strip()}",
        "</supergraph_journey>\n",
    ]
    summary = [f"Journey [bold cyan]{target}[/bold cyan] · Nodes: {len(scope)} · Stripe Alerts: [bold yellow]{len(stripe_hits)}[/bold yellow] · Boundary Any: {len(boundary_hits)} · UX Alerts: {ux_cnt}"]
    return "\n".join(out), summary
