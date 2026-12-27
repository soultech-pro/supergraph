from __future__ import annotations

import ast
import re
from supergraph.graph.builder import RepoSupergraph

PURE_ATOMIC = frozenset({"FE_00_Quark", "FE_00_Skeleton", "FE_01_Atom", "FE_02_Molecule"})
STATEFUL_ROLES = frozenset({"FE_Store", "FE_SDK"})
ORM_CALL_ATTRS = frozenset({"execute", "scalars", "scalar", "query", "get", "refresh"})
HTTP_NO_TIMEOUT_CALLS = frozenset({"requests.get", "requests.post", "requests.put", "requests.delete", "httpx.get", "httpx.post"})
_GO_BLANK_ERR_RE = re.compile(r"^\s*(?:_[a-zA-Z0-9_]*\s*,\s*_\s*:?=|_\s*=\s*[a-zA-Z0-9_.]+\()")


def _check_ts_atomic_leaks(sg: RepoSupergraph, in_scope, finding_cls) -> list:
    out = []
    for u, v, data in sg.digraph.edges(data=True):
        if data.get("kind") != "import" or not in_scope(u):
            continue
        u_r, v_r = sg.digraph.nodes[u].get("role", ""), sg.digraph.nodes[v].get("role", "")
        if u_r in PURE_ATOMIC and v_r in STATEFUL_ROLES:
            out.append(finding_cls("error", "ATOMIC_STATE_LEAK", u, 1, f"{u_r} imports {v_r} ({v}); keep atoms/molecules pure via props"))
    return out


def _count_prop_forwards(tf, prop_name: str) -> int:
    cnt = 0
    for fw in tf.jsx_child_prop_forwards.values():
        if prop_name in fw:
            cnt += 1
    return cnt


def _drilled_only_props(tf) -> list[str]:
    drilled = []
    for f in tf.props_interfaces[0].fields:
        reads = tf.prop_read_counts.get(f.name, 0)
        fw_cnt = _count_prop_forwards(tf, f.name)
        if reads > 0 and fw_cnt > 0 and reads <= fw_cnt:
            drilled.append(f.name)
    return drilled


def check_ts_senior_rules(sg: RepoSupergraph, in_scope, finding_cls) -> list:
    out = _check_ts_atomic_leaks(sg, in_scope, finding_cls)
    for p, tf in sorted(sg.ts_files.items()):
        if not in_scope(p) or not tf.props_interfaces:
            continue
        drilled = _drilled_only_props(tf)
        if len(drilled) >= 5:
            out.append(finding_cls("warn", "EXCESSIVE_PROP_DRILLING", p, tf.props_interfaces[0].lineno, f"{len(drilled)} drilled-only props ({', '.join(drilled[:5])}); group DTO or lift composition"))
    return out


def _scan_py_loop_orm(loop_node: ast.AST, rel_path: str, finding_cls) -> list:
    hits = []
    for sub in ast.walk(loop_node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr in ORM_CALL_ATTRS:
            owner = ast.unparse(sub.func.value)
            if any(tok in owner.lower() for tok in ("session", "db", "repo", "conn")):
                hits.append(finding_cls("warn", "ORM_QUERY_IN_LOOP", rel_path, sub.lineno, f"Potential N+1 DB call '{owner}.{sub.func.attr}()' inside loop; batch fetch instead"))
    return hits


def _scan_py_fault_containment(tree: ast.AST, rel_path: str, finding_cls) -> list:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            out.extend(_scan_py_loop_orm(node, rel_path, finding_cls))
        elif isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
            out.append(finding_cls("warn", "SILENT_EXCEPT_PASS", rel_path, node.lineno, "Silent 'except: pass' swallows faults; log, re-raise, or return explicit fallback"))
        elif isinstance(node, ast.Call) and ast.unparse(node.func) in HTTP_NO_TIMEOUT_CALLS:
            if not any(kw.arg == "timeout" for kw in node.keywords):
                out.append(finding_cls("warn", "UNBOUNDED_HTTP_TIMEOUT", rel_path, node.lineno, f"Sync HTTP call '{ast.unparse(node.func)}' missing explicit timeout="))
    return out


def check_py_senior_rules(sg: RepoSupergraph, in_scope, finding_cls) -> list:
    out = []
    for p, pf in sorted(sg.py_files.items()):
        if in_scope(p) and pf.role != "BE_Test" and not pf.syntax_error:
            out.extend(_scan_py_fault_containment(ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")), p, finding_cls))
    return out


def check_go_senior_rules(sg: RepoSupergraph, in_scope, finding_cls) -> list:
    out = []
    for u, v, data in sg.digraph.edges(data=True):
        if data.get("kind") == "import" and in_scope(u) and "/cmd/" not in f"/{u}" and "/cmd/" in f"/{v}":
            out.append(finding_cls("error", "GO_CMD_IMPORT_VIOLATION", u, 1, f"Package '{u}' must not import entrypoint package '{v}'"))
    for p, gf in sorted(sg.go_files.items()):
        if not in_scope(p) or gf.role == "GO_Test":
            continue
        for idx, ln in enumerate((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if _GO_BLANK_ERR_RE.match(ln):
                out.append(finding_cls("warn", "GO_IGNORED_ERROR", p, idx, "Explicitly ignored return/error via '_'; handle or wrap error"))
    return out
