from __future__ import annotations
import ast
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape
from supergraph.analyzers.tool_orchestrator import scan_gitleaks, scan_reachable_cves
from supergraph.graph.builder import RepoSupergraph

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
AUTH_TOKENS = ("depends", "security", "current_user", "auth", "jwt", "token", "permission", "require_", "verify_", "api_key", "middleware")
SENSITIVE_FIELDS = frozenset({"password", "password_hash", "hashed_password", "secret", "secret_key", "private_key", "api_secret", "ssn"})
RESPONSE_SUFFIXES = ("Response", "Out", "Public", "Read", "View")
SQL_PREFIX_RE = re.compile(r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|DROP)\b", re.IGNORECASE)
SECRET_LITERAL_RE = re.compile(r"\b(?:sk-(?:live|proj)-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{24,}|AKIA[0-9A-Z]{16})\b")
TS_GENERIC_HTTP_RE = re.compile(r"(?:apiClient\.(?:get|post|patch|put|del|delete)|fetch)\s*<\s*([A-Za-z_][A-Za-z0-9_]*)\s*>")
TS_IFACE_BLOCK_RE = re.compile(r"interface\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{([^}]*)\}", re.MULTILINE)

@dataclass(frozen=True)
class SecFinding:
    severity: str
    rule: str
    file: str
    line: int
    detail: str

def _fn_has_auth_guard(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, router_guarded: bool) -> bool:
    if router_guarded:
        return True
    src_sig = ast.unparse(fn_node.args).lower() + " " + " ".join(ast.unparse(d).lower() for d in fn_node.decorator_list)
    return any(tok in src_sig for tok in AUTH_TOKENS)

def _audit_unprotected_routes(sg: RepoSupergraph, rel_p: str, pf, tree: ast.AST) -> list[SecFinding]:
    raw_head = "\n".join((sg.cfg.root / rel_p).read_text(encoding="utf-8", errors="ignore").splitlines()[:60]).lower()
    router_guarded = "dependencies=" in raw_head and any(t in raw_head for t in AUTH_TOKENS)
    fn_by_name = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out: list[SecFinding] = []
    for r in pf.routes:
        is_pub = any(r.path.startswith(pref) for pref in sg.cfg.public_routes)
        fn_node = fn_by_name.get(r.handler)
        if r.method in MUTATING_METHODS and not is_pub and fn_node and not _fn_has_auth_guard(fn_node, router_guarded):
            out.append(SecFinding("high", "UNPROTECTED_MUTATING_ROUTE", rel_p, r.lineno, f"{r.method} {r.path} ({r.handler}) has no visible Auth/RBAC dependency"))
    return out

def _audit_sensitive_dtos(rel_p: str, pf) -> list[SecFinding]:
    out: list[SecFinding] = []
    for model_name, fields in pf.pydantic_models.items():
        leaked = sorted(set(fields) & SENSITIVE_FIELDS) if model_name.endswith(RESPONSE_SUFFIXES) else []
        if leaked:
            out.append(SecFinding("critical", "SENSITIVE_DTO_EXPOSURE", rel_p, 1, f"Output DTO '{model_name}' exposes sensitive field(s): {', '.join(leaked)}"))
    return out

def _is_fstring_sql(call_node: ast.Call) -> bool:
    if not isinstance(call_node.func, ast.Attribute) or call_node.func.attr != "execute" or not call_node.args:
        return False
    first = call_node.args[0]
    if not isinstance(first, ast.JoinedStr):
        return False
    head = "".join(v.value for v in first.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return bool(SQL_PREFIX_RE.search(head))

def _is_shell_true(call_node: ast.Call) -> bool:
    if not ast.unparse(call_node.func).startswith("subprocess."):
        return False
    return any(kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in call_node.keywords)

def _is_wildcard_cors(call_node: ast.Call) -> bool:
    txt = ast.unparse(call_node) if "add_middleware" in ast.unparse(call_node.func) else ""
    return 'allow_origins=["*"]' in txt and "allow_credentials=True" in txt

def _audit_py_ast_sinks(rel_p: str, tree: ast.AST) -> list[SecFinding]:
    out: list[SecFinding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn_txt = ast.unparse(node.func)
        if fn_txt in ("eval", "exec"):
            out.append(SecFinding("high", "DANGEROUS_EVAL_EXEC", rel_p, node.lineno, f"Dynamic code execution via '{fn_txt}()'"))
        elif _is_shell_true(node):
            out.append(SecFinding("high", "SUBPROCESS_SHELL_TRUE", rel_p, node.lineno, "subprocess call with shell=True risks command injection"))
        elif _is_fstring_sql(node):
            out.append(SecFinding("critical", "RAW_SQL_FSTRING_INJECTION", rel_p, node.lineno, "Interpolated f-string passed directly to .execute()"))
        elif _is_wildcard_cors(node):
            out.append(SecFinding("high", "WILDCARD_CORS_WITH_CREDENTIALS", rel_p, node.lineno, "CORS allow_origins=['*'] combined with allow_credentials=True"))
    return out

def _scan_file_secrets_and_xss(root, rel_p: str, check_xss: bool) -> list[SecFinding]:
    out: list[SecFinding] = []
    for idx, ln in enumerate((root / rel_p).read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        if check_xss and "dangerouslySetInnerHTML" in ln:
            out.append(SecFinding("medium", "XSS_DANGEROUS_INNER_HTML", rel_p, idx, "Raw HTML injection sink 'dangerouslySetInnerHTML'"))
        if SECRET_LITERAL_RE.search(ln):
            out.append(SecFinding("critical", "HARDCODED_API_SECRET", rel_p, idx, "Potential hardcoded live token/key literal"))
    return out

def _scan_external_sec_tools(sg: RepoSupergraph) -> list[SecFinding]:
    out: list[SecFinding] = []
    for pkg, vid, reachable in scan_reachable_cves(sg):
        sev = "high" if reachable else "info"
        rule = "REACHABLE_CVE" if reachable else "UNREACHABLE_CVE"
        out.append(SecFinding(sev, rule, "dependencies", 1, f"{vid} in '{pkg}' (reachable_in_graph={str(reachable).lower()})"))
    for fp, ln, rule_id in scan_gitleaks(sg.cfg.root):
        out.append(SecFinding("critical", "GITLEAKS_SECRET", fp, ln, f"Gitleaks detected potential secret ({rule_id})"))
    return out


def run_security_audit(sg: RepoSupergraph) -> tuple[str, list[str], int]:
    """Polyglot AppSec scan: Auth guards, sensitive DTO leaks, SQLi, shell=True, XSS, CORS & secrets."""
    findings: list[SecFinding] = _scan_external_sec_tools(sg)
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role != "FE_Test":
            findings.extend(_scan_file_secrets_and_xss(sg.cfg.root, p, True))
    for p, pf in sorted(sg.py_files.items()):
        if pf.role == "BE_Test" or pf.syntax_error:
            continue
        findings.extend(_scan_file_secrets_and_xss(sg.cfg.root, p, False))
        tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
        findings.extend(_audit_unprotected_routes(sg, p, pf, tree))
        findings.extend(_audit_sensitive_dtos(p, pf))
        findings.extend(_audit_py_ast_sinks(p, tree))

    crit_high = sum(1 for f in findings if f.severity in ("critical", "high"))
    out = [f'<supergraph_security total="{len(findings)}" critical_or_high="{crit_high}">']
    out.extend(f'  <sec_finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</sec_finding>' for f in findings)
    out.append("</supergraph_security>\n")
    col = "red" if crit_high else ("yellow" if findings else "green")
    return "\n".join(out), [f"Security Findings: [bold {col}]{len(findings)}[/bold {col}] (Critical/High: [bold {col}]{crit_high}[/bold {col}])"], crit_high

from supergraph.analyzers.security_contracts_v2_audit import run_contracts_v2_audit as run_contracts_v2_audit
