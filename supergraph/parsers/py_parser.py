from __future__ import annotations

import ast
import pathlib
from dataclasses import dataclass, field
from radon.complexity import cc_visit
from radon.metrics import mi_visit

from supergraph.parsers.py_ast_helpers import (
    build_py_skeleton,
    collect_calls_and_self,
    format_py_args,
    is_protocol_class,
    is_pydantic_model,
    normalize_py_ast_hash,
    resolve_py_imports,
)

ROLE_RULES = (
    ("/presentation/api/", "BE_Router"), ("_router.py", "BE_Router"),
    ("/application/", "BE_UseCase"), ("_uc.py", "BE_UseCase"),
    ("/domain/", "BE_Domain"), ("/infrastructure/db/", "BE_Repository"),
    ("_repo.py", "BE_Repository"), ("/infrastructure/", "BE_InfraAdapter"),
    ("/tests/", "BE_Test"), ("test_", "BE_Test"),
)


@dataclass
class PySymbol:
    kind: str
    name: str
    lineno: int
    end_lineno: int
    params_count: int = 0
    param_names: list[str] = field(default_factory=list)
    complexity: int = 1
    is_protocol: bool = False
    uses_self: bool = True
    self_fields: list[str] = field(default_factory=list)
    is_entrypoint: bool = False
    signature: str = ""
    norm_ast_hash: str = ""
    inner_calls: list[str] = field(default_factory=list)


@dataclass
class PyRoute:
    method: str
    path: str
    handler: str
    lineno: int
    body_model: str | None = None


@dataclass
class PyFileInfo:
    rel_path: str
    lines: int
    role: str
    maintainability_index: float = 100.0
    imports_raw: list[str] = field(default_factory=list)
    resolved_deps: list[str] = field(default_factory=list)
    symbols: list[PySymbol] = field(default_factory=list)
    routes: list[PyRoute] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    env_vars: list[tuple[str, str | None, int]] = field(default_factory=list)
    db_tables: list[str] = field(default_factory=list)
    protocol_line_ranges: list[tuple[int, int]] = field(default_factory=list)
    pydantic_models: dict[str, list[str]] = field(default_factory=dict)
    syntax_error: str | None = None
    skeleton: str = ""


def classify_py_role(rel_path: str) -> str:
    for token, role in ROLE_RULES:
        if token in rel_path:
            return role
    return "BE_Module"


def _iter_runtime_nodes(root: ast.AST):
    stack = [root]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.If) and "TYPE_CHECKING" in ast.unparse(cur.test):
            continue
        yield cur
        stack.extend(ast.iter_child_nodes(cur))


def _clean_params(args: ast.arguments) -> list[str]:
    out: list[str] = []
    for a in args.posonlyargs + args.args + args.kwonlyargs:
        if a.arg not in ("self", "cls"):
            out.append(a.arg)
    return out


def _has_entrypoint_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        if any(tag in ast.unparse(dec) for tag in (".command", "router.", "app.")):
            return True
    defs = [d for d in (*node.args.defaults, *node.args.kw_defaults) if d is not None]
    return any(tag in ast.unparse(d) for d in defs for tag in ("typer.Option", "typer.Argument", "Depends("))


def _extract_router_prefix(node: ast.Assign) -> tuple[str, str] | None:
    if not isinstance(node.value, ast.Call):
        return None
    if "APIRouter" not in ast.unparse(node.value.func):
        return None
    pref = ""
    for kw in node.value.keywords:
        if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
            pref = str(kw.value.value).rstrip("/")
    for tgt in node.targets:
        if isinstance(tgt, ast.Name):
            return tgt.id, pref
    return None


def _extract_call_and_env(node: ast.Call, info: PyFileInfo) -> None:
    if isinstance(node.func, ast.Name):
        info.calls.append(node.func.id)
        return
    if not isinstance(node.func, ast.Attribute):
        return
    info.calls.append(node.func.attr)
    if ast.unparse(node.func) not in ("os.getenv", "os.environ.get") or not node.args:
        return
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        dval = str(node.args[1].value) if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else None
        info.env_vars.append((first.value, dval, node.lineno))


def _scan_imports_and_calls(tree: ast.AST, info: PyFileInfo) -> tuple[list[tuple[str, int]], dict[str, str]]:
    raw_imps: list[tuple[str, int]] = []
    prefixes: dict[str, str] = {}
    for node in _iter_runtime_nodes(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                info.imports_raw.append(n.name)
                raw_imps.append((n.name, 0))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            info.imports_raw.append(f"{'.' * node.level}{mod}")
            raw_imps.append((mod, node.level))
            if mod:
                raw_imps.extend((f"{mod}.{n.name}", node.level) for n in node.names)
        elif isinstance(node, ast.Assign):
            rp = _extract_router_prefix(node)
            if rp:
                prefixes[rp[0]] = rp[1]
        elif isinstance(node, ast.Call):
            _extract_call_and_env(node, info)
    return raw_imps, prefixes


def _extract_pydantic_fields(node: ast.ClassDef) -> list[str]:
    fields: list[str] = []
    for it in node.body:
        if isinstance(it, ast.AnnAssign) and isinstance(it.target, ast.Name):
            fields.append(it.target.id)
    return fields


def _extract_tablename(node: ast.ClassDef) -> str | None:
    for item in node.body:
        if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant):
            for t in item.targets:
                if isinstance(t, ast.Name) and t.id == "__tablename__":
                    return str(item.value.value)
    return None


def _record_class_metadata(node: ast.ClassDef, end_l: int, is_proto: bool, info: PyFileInfo) -> None:
    if is_proto:
        info.protocol_line_ranges.append((node.lineno, end_l))
    if is_pydantic_model(node):
        fields = _extract_pydantic_fields(node)
        if fields:
            info.pydantic_models[node.name] = fields
    tbl = _extract_tablename(node)
    if tbl:
        info.db_tables.append(tbl)


def _build_method_symbol(cls_name: str, item: ast.FunctionDef | ast.AsyncFunctionDef, is_proto: bool, cc_map: dict[int, int]) -> PySymbol:
    m_end = getattr(item, "end_lineno", item.lineno)
    p_names = _clean_params(item.args)
    icalls, sfields, uses_s = collect_calls_and_self(item)
    has_self = any(a.arg == "self" for a in item.args.args)
    h = "" if is_proto or (m_end - item.lineno < 6) else normalize_py_ast_hash(item)
    return PySymbol(
        kind="method", name=f"{cls_name}.{item.name}", lineno=item.lineno, end_lineno=m_end,
        params_count=len(p_names), param_names=p_names, complexity=cc_map.get(item.lineno, 1),
        is_protocol=is_proto, uses_self=(uses_s if has_self else True), self_fields=sfields,
        signature=f"def {cls_name}.{item.name}({format_py_args(item.args)})", norm_ast_hash=h, inner_calls=icalls,
    )


def _normalize_v1_path(pref: str, raw_p: str) -> str:
    full_p = raw_p if raw_p.startswith("/v1") else f"{pref}{raw_p}"
    if full_p.startswith("/v1"):
        return full_p
    sep = "" if full_p.startswith("/") else "/"
    return f"/v1{sep}{full_p}"


def _parse_single_route_dec(dec: ast.expr, prefixes: dict[str, str]) -> tuple[str, str] | None:
    if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute) or not dec.args:
        return None
    method = dec.func.attr.upper()
    first = dec.args[0]
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not isinstance(first, ast.Constant):
        return None
    r_obj = dec.func.value.id if isinstance(dec.func.value, ast.Name) else ""
    return method, _normalize_v1_path(prefixes.get(r_obj, ""), str(first.value))


def _find_body_annotation(args: ast.arguments) -> str | None:
    for a in args.args:
        if a.arg == "body" and a.annotation is not None:
            return ast.unparse(a.annotation)
    return None


def _extract_routes_from_fn(node: ast.FunctionDef | ast.AsyncFunctionDef, prefixes: dict[str, str], out: list[PyRoute]) -> None:
    body_mod = _find_body_annotation(node.args)
    for dec in node.decorator_list:
        parsed = _parse_single_route_dec(dec, prefixes)
        if parsed:
            out.append(PyRoute(method=parsed[0], path=parsed[1], handler=node.name, lineno=node.lineno, body_model=body_mod))


def _scan_symbols_and_routes(tree: ast.AST, cc_map: dict[int, int], prefixes: dict[str, str], info: PyFileInfo) -> None:
    method_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            end_l = getattr(node, "end_lineno", node.lineno)
            is_proto = is_protocol_class(node)
            _record_class_metadata(node, end_l, is_proto, info)
            info.symbols.append(PySymbol(kind="class", name=node.name, lineno=node.lineno, end_lineno=end_l, complexity=cc_map.get(node.lineno, 1), is_protocol=is_proto, signature=f"class {node.name}"))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    method_lines.add(item.lineno)
                    info.symbols.append(_build_method_symbol(node.name, item, is_proto, cc_map))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _extract_routes_from_fn(node, prefixes, info.routes)
            if node.lineno not in method_lines:
                f_end = getattr(node, "end_lineno", node.lineno)
                p_names = _clean_params(node.args)
                icalls, _, _ = collect_calls_and_self(node)
                h = "" if (f_end - node.lineno < 6) else normalize_py_ast_hash(node)
                info.symbols.append(PySymbol(kind="function", name=node.name, lineno=node.lineno, end_lineno=f_end, params_count=len(p_names), param_names=p_names, complexity=cc_map.get(node.lineno, 1), is_entrypoint=_has_entrypoint_decorator(node), signature=f"def {node.name}({format_py_args(node.args)})", norm_ast_hash=h, inner_calls=icalls))


def parse_python_file(root: pathlib.Path, path: pathlib.Path) -> PyFileInfo:
    rel = str(path.relative_to(root)).replace("\\", "/")
    src = path.read_text(encoding="utf-8", errors="ignore")
    info = PyFileInfo(rel_path=rel, lines=len(src.splitlines()), role=classify_py_role(rel))
    try:
        tree = ast.parse(src, filename=rel)
    except SyntaxError as exc:
        info.syntax_error = f"line {exc.lineno}: {exc.msg}"
        return info
    try:
        info.maintainability_index = round(float(mi_visit(src, multi=True)), 1)
    except Exception:
        info.maintainability_index = 100.0
    try:
        cc_map = {b.lineno: int(b.complexity) for b in cc_visit(src)}
    except Exception:
        cc_map = {}

    raw_imps, prefixes = _scan_imports_and_calls(tree, info)
    _scan_symbols_and_routes(tree, cc_map, prefixes, info)
    info.resolved_deps = resolve_py_imports(root, path, raw_imps)
    info.calls = sorted(set(info.calls))
    info.skeleton = build_py_skeleton(tree)
    return info
