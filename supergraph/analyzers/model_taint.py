from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph

PII_TOKENS = frozenset({"email", "phone", "token", "password", "password_hash", "ip_address", "ssn", "secret"})
LOG_SINKS = frozenset({"print", "debug", "info", "warning", "error", "exception", "critical"})
DANGEROUS_SINKS = frozenset({"Path", "open", "system", "popen", "run", "Popen"})
_TS_LOG_PII_RE = re.compile(r"console\.(?:log|info|warn|error)\([^)]*\b(email|phone|token|password|ip_address|secret)\b", re.IGNORECASE)


@dataclass(frozen=True)
class TaintFinding:
    severity: str
    rule: str
    file: str
    line: int
    detail: str


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _arg_identifiers(call_node: ast.Call) -> set[str]:
    ids: set[str] = set()
    for sub in ast.walk(call_node):
        if isinstance(sub, ast.Name):
            ids.add(sub.id.lower())
        elif isinstance(sub, ast.Attribute):
            ids.add(sub.attr.lower())
    return ids


def _scan_py_pii_logs(rel_p: str, tree: ast.AST) -> list[TaintFinding]:
    out: list[TaintFinding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in LOG_SINKS:
            leaked = sorted(_arg_identifiers(node) & PII_TOKENS)
            if leaked:
                out.append(TaintFinding("high", "PYSA_PII_IN_LOG", rel_p, node.lineno, f"PII field(s) {', '.join(leaked)} passed into log/print sink"))
    return out


def _scan_py_route_taint(rel_p: str, pf, tree: ast.AST) -> list[TaintFinding]:
    route_fns = {r.handler for r in pf.routes}
    if not route_fns:
        return []
    out: list[TaintFinding] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name not in route_fns:
            continue
        params = {a.arg.lower() for a in node.args.args if a.arg not in ("self", "request", "db", "session", "current_user")}
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and _call_name(sub) in DANGEROUS_SINKS:
                tainted = sorted(_arg_identifiers(sub) & params)
                if tainted:
                    out.append(TaintFinding("critical", "PYSA_UNTRUSTED_INPUT_SINK", rel_p, sub.lineno, f"Route param(s) {', '.join(tainted)} flow into '{_call_name(sub)}()'"))
    return out


def scan_pysa_taint(sg: RepoSupergraph) -> list[TaintFinding]:
    """Meta Pysa-style lightweight AST taint & PII lineage scanner."""
    findings: list[TaintFinding] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role == "BE_Test" or pf.syntax_error:
            continue
        tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
        findings.extend(_scan_py_pii_logs(p, tree))
        findings.extend(_scan_py_route_taint(p, pf, tree))
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role == "FE_Test":
            continue
        for idx, ln in enumerate((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            m = _TS_LOG_PII_RE.search(ln)
            if m:
                findings.append(TaintFinding("high", "PYSA_PII_IN_CONSOLE_LOG", p, idx, f"PII token '{m.group(1)}' logged to browser console"))
    return findings


def _class_enum_values(node: ast.ClassDef) -> list[str]:
    if not any("Enum" in ast.unparse(b) for b in node.bases):
        return []
    return [t.id for st in node.body if isinstance(st, ast.Assign) for t in st.targets if isinstance(t, ast.Name) and not t.id.startswith("_")]


def _extract_enum_states(sg: RepoSupergraph, entity_low: str) -> dict[str, list[str]]:
    enums: dict[str, list[str]] = {}
    for p, pf in sorted(sg.py_files.items()):
        if pf.syntax_error or pf.role == "BE_Test":
            continue
        tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and entity_low in node.name.lower():
                vals = _class_enum_values(node)
                if vals:
                    enums[f"{p}:{node.name}"] = vals
    return enums


def _detect_state_drift(sg: RepoSupergraph, enum_map: dict[str, list[str]]) -> list[str]:
    if not enum_map or not sg.ts_files:
        return []
    fe_corpus = "\n".join((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore") for p in sg.ts_files)
    drifts: list[str] = []
    for owner, states in enum_map.items():
        for st in states:
            if st not in fe_corpus and st.lower() not in fe_corpus.lower():
                drifts.append(f"{owner}::{st} not referenced in frontend TS/React code")
    return drifts


def _find_entity_touchpoints(sg: RepoSupergraph, entity_low: str) -> tuple[list[str], list[str]]:
    models, mutations = [], []
    for p, pf in sorted(sg.py_files.items()):
        if pf.role == "BE_Test":
            continue
        if any(entity_low in t.lower() for t in pf.db_tables) or any(entity_low in m.lower() for m in pf.pydantic_models):
            models.append(p)
        if any(entity_low in s.name.lower() for s in pf.symbols):
            mutations.append(p)
    return sorted(set(models)), sorted(set(mutations))


def run_model_xray(sg: RepoSupergraph, entity: str) -> tuple[str, list[str]]:
    """Entity Lifecycle X-Ray: DB/DTO schema, Enum states, State Machine Drift (BE <-> FE) & PII taint."""
    e_low = entity.strip().lower()
    models, mutations = _find_entity_touchpoints(sg, e_low)
    enums = _extract_enum_states(sg, e_low)
    drifts = _detect_state_drift(sg, enums)
    taints = [f for f in scan_pysa_taint(sg) if e_low in f.file.lower() or e_low in f.detail.lower() or not e_low]

    out = [f'<supergraph_model entity="{escape(entity)}" model_files="{len(models)}" mutation_files="{len(mutations)}" enums="{len(enums)}" state_drifts="{len(drifts)}" taint_alerts="{len(taints)}">']
    out.extend(f'  <model_file path="{escape(p)}"/>' for p in models[:15])
    out.extend(f'  <mutation_file path="{escape(p)}"/>' for p in mutations[:15])
    for owner, vals in enums.items():
        out.append(f'  <state_enum owner="{escape(owner)}" states="{escape(",".join(vals))}"/>')
    out.extend(f"  <state_machine_drift>{escape(d)}</state_machine_drift>" for d in drifts)
    out.extend(f'  <taint_finding severity="{t.severity}" rule="{t.rule}" file="{escape(t.file)}" line="{t.line}">{escape(t.detail)}</taint_finding>' for t in taints[:20])
    out.append("</supergraph_model>\n")

    col = "red" if (drifts or taints) else "green"
    summary = [f"Entity [bold cyan]{entity}[/bold cyan] · Models: {len(models)} · Enums: {len(enums)} · State Drifts: [bold {col}]{len(drifts)}[/bold {col}] · Pysa Taints: [bold {col}]{len(taints)}[/bold {col}]"]
    return "\n".join(out), summary
