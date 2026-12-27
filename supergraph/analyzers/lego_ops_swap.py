from __future__ import annotations
import ast
import re
from xml.sax.saxutils import escape
from supergraph.graph.builder import RepoSupergraph, build_repo_supergraph

def _find_py_protocol_methods(sg: RepoSupergraph, contract_name: str) -> tuple[str | None, set[str]]:
    for p, pf in sorted(sg.py_files.items()):
        if pf.syntax_error:
            continue
        tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == contract_name:
                methods = {n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")}
                return p, methods
    return None, set()

def _match_py_class_impl(node: ast.ClassDef, contract_name: str, req_methods: set[str]) -> str | None:
    if node.name == contract_name:
        return None
    bases = {ast.unparse(b) for b in node.bases}
    if contract_name in bases:
        return "explicit-inheritance"
    cls_methods = {n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")}
    return "structural-protocol-match" if (req_methods and req_methods.issubset(cls_methods)) else None

def _find_py_implementations(sg: RepoSupergraph, contract_name: str, req_methods: set[str]) -> list[tuple[str, str, str]]:
    hits: list[tuple[str, str, str]] = []
    for p, pf in sorted(sg.py_files.items()):
        if pf.syntax_error or pf.role == "BE_Test":
            continue
        tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                kind = _match_py_class_impl(node, contract_name, req_methods)
                if kind:
                    hits.append((p, node.name, kind))
    return hits

def _find_ts_implementations(sg: RepoSupergraph, contract_name: str) -> list[tuple[str, str, str]]:
    pat = re.compile(rf"\bclass\s+([A-Za-z_][A-Za-z0-9_]*)\s+implements\s+[^{{]*\b{re.escape(contract_name)}\b")
    hits: list[tuple[str, str, str]] = []
    for p, tf in sorted(sg.ts_files.items()):
        if tf.role == "FE_Test":
            continue
        for m in pat.finditer((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")):
            hits.append((p, m.group(1), "ts-implements"))
    return hits

def run_lego_swap(sg: RepoSupergraph, contract_name: str) -> tuple[str, list[str]]:
    """List all concrete classes/adapters implementing a Python Protocol/ABC or TS interface."""
    def_path, req_methods = _find_py_protocol_methods(sg, contract_name)
    impls = _find_py_implementations(sg, contract_name, req_methods) + _find_ts_implementations(sg, contract_name)
    out = [f'<supergraph_lego_swap contract="{escape(contract_name)}" defined_in="{escape(def_path or "")}" implementations="{len(impls)}">']
    for p, cls_nm, kind in impls:
        out.append(f'  <implementation path="{escape(p)}" class="{escape(cls_nm)}" match="{kind}"/>')
    out.append("</supergraph_lego_swap>\n")
    return "\n".join(out), [f"Contract: [bold cyan]{contract_name}[/bold cyan] · Swappable Implementations: [bold green]{len(impls)}[/bold green]"]
