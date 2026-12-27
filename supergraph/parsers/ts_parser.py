from __future__ import annotations

import hashlib
import pathlib
import re
from dataclasses import dataclass, field
from tree_sitter import Language, Parser
import tree_sitter_javascript as ts_js
import tree_sitter_typescript as ts_ts

from supergraph.parsers.ts_props_hooks import (
    JsxBranchCandidate,
    TsPropField,
    TsPropsInterface,
    analyze_hook_internals,
    collect_ts_ids,
    count_prop_reads,
    extract_jsx_branch_candidates,
    parse_props_interface,
    walk_ts,
)

__all__ = ["JsxBranchCandidate", "TsFileInfo", "TsHttpCall", "TsPropField", "TsPropsInterface", "TsSymbol", "parse_ts_file"]

_PARSER_CACHE: dict[str, Parser] = {}
BRANCH_TYPES = frozenset({"if_statement", "for_statement", "for_in_statement", "while_statement", "do_statement", "switch_case", "catch_clause", "ternary_expression", "binary_expression"})
TS_ROLE_RULES = (
    ("/00-quarks/", "FE_00_Quark"), ("/00-skeletons/", "FE_00_Skeleton"),
    ("/01-atoms/", "FE_01_Atom"), ("/02-molecules/", "FE_02_Molecule"),
    ("/03-organisms/", "FE_03_Organism"), ("/04-templates/", "FE_04_Template"),
    ("/05-screens/", "FE_05_Screen"), ("/stores/", "FE_Store"),
    ("/sdk/", "FE_SDK"), ("__tests__", "FE_Test"), (".test.", "FE_Test"),
)
SKIP_PAYLOAD_KEYS = frozenset({"method", "headers", "body", "Content", "credentials"})

_HTTP_RE = re.compile(r"(?:apiClient\.(get|post|patch|put|del|delete)|fetch)\s*(?:<[^(;]*>)?\s*\(\s*(?:\x60([^\x60]+)\x60|\x27([^\x27]+)\x27|\x22([^\x22]+)\x22)", re.MULTILINE)
_FETCH_METHOD_RE = re.compile(r"method\s*:\s*[\x27\x22](GET|POST|PUT|PATCH|DELETE)[\x27\x22]", re.IGNORECASE)
_ENV_RE = re.compile(r"import\.meta\.env\.([A-Z][A-Z0-9_]+)|env(?:\?)?\.\s*([A-Z][A-Z0-9_]+)|env(?:\?)?\[\s*[\x27\x22]([A-Z][A-Z0-9_]+)[\x27\x22]\s*\]")
_I18N_STATIC_RE = re.compile(r"(?:tUi\([^,]+,\s*[^,]+,\s*|uiDict\s*\[\s*)[\x27\x22]([a-z0-9_]+\.[a-z0-9_.-]+)[\x27\x22]")
_I18N_TPL_RE = re.compile(r"(?:tUi\([^,]+,\s*[^,]+,\s*|uiDict\s*\[\s*)\x60([a-z0-9_]+\.[a-z0-9_.-]*)\$\{")
_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\b")


@dataclass
class TsSymbol:
    kind: str
    name: str
    lineno: int
    end_lineno: int
    exported: bool
    params_count: int = 0
    complexity: int = 1
    norm_ast_hash: str = ""
    inner_calls: list[str] = field(default_factory=list)
    state_vars: list[str] = field(default_factory=list)
    sub_functions: list[tuple[str, int, int, list[str]]] = field(default_factory=list)


@dataclass
class TsHttpCall:
    caller_fn: str
    method: str
    endpoint_pattern: str
    lineno: int
    payload_keys: list[str] = field(default_factory=list)


@dataclass
class TsFileInfo:
    rel_path: str
    lines: int
    role: str
    imports_raw: list[str] = field(default_factory=list)
    named_imports: dict[str, list[str]] = field(default_factory=dict)
    re_exports: list[str] = field(default_factory=list)
    resolved_deps: list[str] = field(default_factory=list)
    design_system_pkgs: list[str] = field(default_factory=list)
    symbols: list[TsSymbol] = field(default_factory=list)
    props_interfaces: list[TsPropsInterface] = field(default_factory=list)
    jsx_child_prop_forwards: dict[str, list[str]] = field(default_factory=dict)
    prop_read_counts: dict[str, int] = field(default_factory=dict)
    jsx_extract_branches: list[JsxBranchCandidate] = field(default_factory=list)
    http_calls: list[TsHttpCall] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    env_vars: list[tuple[str, int]] = field(default_factory=list)
    i18n_keys: list[tuple[str, bool, int]] = field(default_factory=list)
    hardcoded_hex: list[tuple[str, int]] = field(default_factory=list)
    skeleton: str = ""


@dataclass
class _TsParseCtx:
    root: pathlib.Path
    path: pathlib.Path
    src_bytes: bytes
    info: TsFileInfo
    deps: set[str] = field(default_factory=set)
    ds_pkgs: set[str] = field(default_factory=set)
    calls: set[str] = field(default_factory=set)

    def _txt(self, node) -> str:
        return self.src_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="ignore")


def classify_ts_role(rel_path: str) -> str:
    for token, role in TS_ROLE_RULES:
        if token in rel_path:
            return role
    return "FE_Module"


def _get_ts_parser(ext: str) -> Parser:
    key = "tsx" if ext == ".tsx" else ("js" if ext in (".js", ".jsx") else "ts")
    if key not in _PARSER_CACHE:
        cap = ts_ts.language_tsx() if key == "tsx" else (ts_js.language() if key == "js" else ts_ts.language_typescript())
        _PARSER_CACHE[key] = Parser(Language(cap))
    return _PARSER_CACHE[key]


def resolve_local_ts_import(root: pathlib.Path, from_file: pathlib.Path, spec: str) -> str | None:
    if spec.startswith("@/"):
        anchor = next((p for p in from_file.parents if p.name == "src"), root / "src")
        base = (anchor / spec[2:]).resolve()
    elif spec.startswith("."):
        base = (from_file.parent / spec).resolve()
    else:
        return None
    for c in (base, base.with_suffix(".ts"), base.with_suffix(".tsx"), base.with_suffix(".js"), base / "index.ts", base / "index.tsx"):
        if c.is_file() and c.is_relative_to(root):
            return str(c.relative_to(root)).replace("\\", "/")
    return None


def _calc_ts_cc_and_hash(node, src_bytes: bytes) -> tuple[int, str]:
    cc = 1
    tokens: list[str] = []
    for cur in walk_ts(node):
        t = cur.type
        if t in BRANCH_TYPES:
            s = src_bytes[cur.start_byte:cur.end_byte].decode("utf-8", errors="ignore") if t == "binary_expression" else "&&"
            if any(op in s for op in ("&&", "||", "??")):
                cc += 1
        tokens.append("ID" if "identifier" in t else ("LIT" if t in ("string", "number", "template_string") else t))
    span = node.end_point[0] - node.start_point[0] + 1
    return cc, (hashlib.sha1("|".join(tokens).encode("utf-8")).hexdigest()[:16] if span >= 7 else "")


def _count_params(node) -> int:
    params = node.child_by_field_name("parameters") if node else None
    if not params:
        return 0
    return sum(1 for c in params.children if c.type in ("required_parameter", "optional_parameter", "identifier"))


def _collapse_placeholder(n, depth: int) -> bytes | None:
    span = n.end_point[0] - n.start_point[0]
    if n.type == "statement_block" and depth >= 1 and span >= 2:
        return b"{ /* ... */ }"
    if n.type == "object" and span >= 8:
        return b"{ /* ... */ }"
    if n.type == "array" and span >= 8:
        return b"[ /* ... */ ]"
    return None


def _build_ts_skeleton(root_node, src_bytes: bytes) -> str:
    ranges: list[tuple[int, int, bytes]] = []

    def collect(n, depth: int = 0):
        placeholder = _collapse_placeholder(n, depth)
        if placeholder is not None:
            ranges.append((n.start_byte, n.end_byte, placeholder))
            return
        inc = 1 if n.type in ("function_declaration", "arrow_function", "method_definition", "function_expression") else 0
        for ch in n.children:
            collect(ch, depth + inc)

    collect(root_node, 0)
    if not ranges:
        return src_bytes.decode("utf-8", errors="ignore")
    out = bytearray()
    cur = 0
    for s, e, rep in sorted(ranges, key=lambda x: x[0]):
        if s >= cur:
            out.extend(src_bytes[cur:s] + rep)
            cur = e
    out.extend(src_bytes[cur:])
    return out.decode("utf-8", errors="ignore")


def _clean_http_endpoint(raw_ep: str) -> str:
    trimmed = re.sub(r"\$\{[^}]*\?.*$", "", raw_ep.strip())
    ep = re.sub(r"\$\{[^}]+\}", "{param}", trimmed).split("?")[0].rstrip("/")
    if not ep.startswith("/") or ep in ("/v1", "/v1{param}"):
        return ""
    return ep if ep.startswith("/v1") else "/v1" + ep


def _resolve_http_method(explicit_verb: str | None, tail: str) -> str:
    if explicit_verb:
        verb = explicit_verb.upper()
    else:
        mm = _FETCH_METHOD_RE.search(tail)
        verb = mm.group(1).upper() if mm else "GET"
    return "DELETE" if verb == "DEL" else verb


def _extract_http_in_fn(fn_name: str, fn_src: str, start_line: int, out: list[TsHttpCall]) -> None:
    for m in _HTTP_RE.finditer(fn_src):
        tail = fn_src[m.end():m.end() + 240]
        method = _resolve_http_method(m.group(1), tail)
        norm = _clean_http_endpoint(m.group(2) or m.group(3) or m.group(4) or "")
        if norm:
            raw_keys = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*:", tail.split(")")[0])
            p_keys = [k for k in raw_keys if k not in SKIP_PAYLOAD_KEYS]
            out.append(TsHttpCall(caller_fn=fn_name, method=method, endpoint_pattern=norm, lineno=start_line + fn_src[:m.start()].count("\n"), payload_keys=p_keys))


def _handle_import_or_reexport(ctx: _TsParseCtx, node, is_reexport: bool) -> None:
    src_n = node.child_by_field_name("source")
    if not src_n:
        return
    spec = ctx._txt(src_n).strip("\x27\x22")
    if not is_reexport:
        ctx.info.imports_raw.append(spec)
    if spec.startswith("@astryxdesign/core/"):
        ctx.ds_pkgs.add(spec.replace("@astryxdesign/core/", ""))
    res = resolve_local_ts_import(ctx.root, ctx.path, spec)
    if not res:
        return
    ctx.deps.add(res)
    if is_reexport:
        ctx.info.re_exports.append(res)
    spec_type = "export_specifier" if is_reexport else "import_specifier"
    names = [ctx._txt(s).split(" as ")[0].replace("type ", "").strip() for s in walk_ts(node) if s.type == spec_type]
    if names:
        ctx.info.named_imports.setdefault(res, []).extend(names)


def _record_fn_symbol(ctx: _TsParseCtx, name: str, node, exported: bool) -> None:
    cc, h = _calc_ts_cc_and_hash(node, ctx.src_bytes)
    svars, subfns = analyze_hook_internals(node, ctx.src_bytes)
    ctx.info.symbols.append(TsSymbol(
        kind="function", name=name, lineno=node.start_point[0] + 1, end_lineno=node.end_point[0] + 1,
        exported=exported, params_count=_count_params(node), complexity=cc, norm_ast_hash=h,
        inner_calls=collect_ts_ids(node, ctx.src_bytes), state_vars=svars, sub_functions=subfns,
    ))
    _extract_http_in_fn(name, ctx._txt(node), node.start_point[0] + 1, ctx.info.http_calls)


def _inspect_lexical_decl(ctx: _TsParseCtx, node, exported: bool) -> None:
    for ch in node.children:
        if ch.type != "variable_declarator":
            continue
        nm, val = ch.child_by_field_name("name"), ch.child_by_field_name("value")
        if not nm or nm.type != "identifier":
            continue
        if val and val.type in ("arrow_function", "function_expression"):
            _record_fn_symbol(ctx, ctx._txt(nm), val, exported)
        else:
            ctx.info.symbols.append(TsSymbol(kind="const", name=ctx._txt(nm), lineno=ch.start_point[0] + 1, end_lineno=ch.end_point[0] + 1, exported=exported))


def _inspect_type_decl(ctx: _TsParseCtx, node, exported: bool) -> None:
    nm = node.child_by_field_name("name")
    if nm:
        ctx.info.symbols.append(TsSymbol(kind="type", name=ctx._txt(nm), lineno=node.start_point[0] + 1, end_lineno=node.end_point[0] + 1, exported=exported))
    if node.type == "interface_declaration":
        p_iface = parse_props_interface(node, ctx.src_bytes)
        if p_iface:
            ctx.info.props_interfaces.append(p_iface)


def _inspect_top_stmt(ctx: _TsParseCtx, node, exported: bool) -> None:
    t = node.type
    if t == "export_statement":
        _handle_import_or_reexport(ctx, node, True)
        for ch in node.children:
            if ch.type not in ("export", ";"):
                _inspect_top_stmt(ctx, ch, True)
    elif t == "import_statement":
        _handle_import_or_reexport(ctx, node, False)
    elif t == "function_declaration":
        nm = node.child_by_field_name("name")
        _record_fn_symbol(ctx, ctx._txt(nm) if nm else "<anon>", node, exported)
    elif t in ("interface_declaration", "type_alias_declaration"):
        _inspect_type_decl(ctx, node, exported)
    elif t == "lexical_declaration":
        _inspect_lexical_decl(ctx, node, exported)


def _handle_call_expr(ctx: _TsParseCtx, node) -> None:
    fn_n = node.child_by_field_name("function")
    args_n = node.child_by_field_name("arguments")
    if not fn_n:
        return
    if fn_n.type == "import" and args_n:
        for ach in args_n.children:
            if ach.type == "string":
                res = resolve_local_ts_import(ctx.root, ctx.path, ctx._txt(ach).strip("\x27\x22"))
                if res:
                    ctx.deps.add(res)
        return
    prop = fn_n.child_by_field_name("property") if fn_n.type == "member_expression" else fn_n
    if prop and prop.type in ("identifier", "property_identifier"):
        ctx.calls.add(ctx._txt(prop))


def _handle_jsx_element(ctx: _TsParseCtx, node, prop_names: set[str]) -> None:
    nm = node.child_by_field_name("name")
    tag = ctx._txt(nm).split(".")[0] if nm else ""
    if not tag[:1].isupper():
        return
    ctx.calls.add(tag)
    if not prop_names:
        return
    el_txt = ctx._txt(node)
    cur = ctx.info.jsx_child_prop_forwards.setdefault(tag, [])
    for p in prop_names:
        if p not in cur and re.search(rf"\b(?:p|props)\.{re.escape(p)}\b|\b{re.escape(p)}\b", el_txt):
            cur.append(p)


def _scan_jsx_and_calls(ctx: _TsParseCtx, root_node, prop_names: set[str]) -> None:
    for n in walk_ts(root_node):
        if n.type == "call_expression":
            _handle_call_expr(ctx, n)
        elif n.type in ("jsx_opening_element", "jsx_self_closing_element"):
            _handle_jsx_element(ctx, n, prop_names)
        elif n.type == "ternary_expression" and prop_names:
            ctx.info.jsx_extract_branches.extend(extract_jsx_branch_candidates(n, prop_names, ctx.src_bytes))


def _scan_lines_regex(src_text: str, info: TsFileInfo) -> None:
    for idx, line in enumerate(src_text.splitlines(), 1):
        for em in _ENV_RE.finditer(line):
            ev = next(g for g in em.groups() if g)
            if ev.startswith("VITE_") or ev in {"DEV", "PROD", "MODE", "VITEST"}:
                info.env_vars.append((ev, idx))
        info.i18n_keys.extend((m.group(1), False, idx) for m in _I18N_STATIC_RE.finditer(line))
        info.i18n_keys.extend((m.group(1), True, idx) for m in _I18N_TPL_RE.finditer(line))
        info.hardcoded_hex.extend((m.group(0), idx) for m in _HEX_COLOR_RE.finditer(line))


def parse_ts_file(root: pathlib.Path, path: pathlib.Path) -> TsFileInfo:
    rel = str(path.relative_to(root)).replace("\\", "/")
    src_bytes = path.read_bytes()
    src_text = src_bytes.decode("utf-8", errors="ignore")
    info = TsFileInfo(rel_path=rel, lines=len(src_text.splitlines()), role=classify_ts_role(rel))
    root_node = _get_ts_parser(path.suffix).parse(src_bytes).root_node

    ctx = _TsParseCtx(root=root, path=path, src_bytes=src_bytes, info=info)
    for top_ch in root_node.children:
        _inspect_top_stmt(ctx, top_ch, False)

    prop_names = {f.name for iface in info.props_interfaces for f in iface.fields}
    _scan_jsx_and_calls(ctx, root_node, prop_names)
    if prop_names:
        info.prop_read_counts = count_prop_reads(src_text, prop_names)
    _scan_lines_regex(src_text, info)

    info.design_system_pkgs = sorted(ctx.ds_pkgs)
    info.resolved_deps = sorted(ctx.deps)
    info.calls = sorted(ctx.calls)
    info.skeleton = _build_ts_skeleton(root_node, src_bytes)
    return info
