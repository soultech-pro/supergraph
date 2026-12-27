from __future__ import annotations

import hashlib
import pathlib
import re
from dataclasses import dataclass, field
from tree_sitter import Language, Parser
import tree_sitter_go as ts_go

_GO_PARSER: Parser | None = None
_GO_BRANCHES = frozenset({"if_statement", "for_statement", "expression_switch_statement", "type_switch_statement", "select_statement", "communication_case", "expression_case", "binary_expression"})
_GO_ENV_RE = re.compile(r'os\.(?:Getenv|LookupEnv)\(\s*"([A-Z][A-Z0-9_]+)"\s*\)')
_GO_ROUTE_RE = re.compile(r'\.(GET|POST|PUT|PATCH|DELETE|HandleFunc|Get|Post|Put|Delete)\(\s*"([^"]+)"')


def _parser() -> Parser:
    global _GO_PARSER
    if _GO_PARSER is None:
        _GO_PARSER = Parser(Language(ts_go.language()))
    return _GO_PARSER


@dataclass
class GoSymbol:
    kind: str
    name: str
    lineno: int
    end_lineno: int
    exported: bool
    params_count: int = 0
    complexity: int = 1
    norm_ast_hash: str = ""
    receiver: str = ""
    inner_calls: list[str] = field(default_factory=list)


@dataclass
class GoFileInfo:
    rel_path: str
    package: str
    lines: int
    role: str
    imports_raw: list[str] = field(default_factory=list)
    resolved_deps: list[str] = field(default_factory=list)
    symbols: list[GoSymbol] = field(default_factory=list)
    routes: list[tuple[str, str, int]] = field(default_factory=list)
    env_vars: list[tuple[str, int]] = field(default_factory=list)
    skeleton: str = ""


@dataclass
class _GoParseCtx:
    root: pathlib.Path
    path: pathlib.Path
    raw: bytes
    mod_prefix: str
    info: GoFileInfo
    collapse: list[tuple[int, int]] = field(default_factory=list)

    def _txt(self, n) -> str:
        return self.raw[n.start_byte:n.end_byte].decode("utf-8", errors="ignore")


def _walk(node):
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(reversed(cur.children))


def _cc_and_hash(node, src: bytes) -> tuple[int, str]:
    cc = 1
    toks: list[str] = []
    for sub in _walk(node):
        t = sub.type
        if t in _GO_BRANCHES:
            s = src[sub.start_byte:sub.end_byte].decode("utf-8", errors="ignore") if t == "binary_expression" else "&&"
            if "&&" in s or "||" in s:
                cc += 1
        toks.append("ID" if "identifier" in t else t)
    span = node.end_point[0] - node.start_point[0] + 1
    return cc, (hashlib.sha1("|".join(toks).encode("utf-8")).hexdigest()[:16] if span >= 7 else "")


def _read_go_mod_prefix(root: pathlib.Path) -> str:
    gomod = root / "go.mod"
    if not gomod.is_file():
        return ""
    for ln in gomod.read_text(encoding="utf-8", errors="ignore").splitlines():
        if ln.startswith("module "):
            return ln.split()[1].strip()
    return ""


def _resolve_go_import(ctx: _GoParseCtx, imp: str) -> list[str]:
    if not ctx.mod_prefix or not imp.startswith(ctx.mod_prefix + "/"):
        return []
    sub_dir = ctx.root / imp[len(ctx.mod_prefix) + 1:]
    if not sub_dir.is_dir():
        return []
    return [str(gf.relative_to(ctx.root)).replace("\\", "/") for gf in sorted(sub_dir.glob("*.go")) if not gf.name.endswith("_test.go") and gf != ctx.path]


def _go_receiver_and_calls(ctx: _GoParseCtx, ch) -> tuple[str, list[str]]:
    recv_n = ch.child_by_field_name("receiver")
    recv = ""
    if recv_n:
        ids = [ctx._txt(n) for n in _walk(recv_n) if n.type == "type_identifier"]
        recv = ids[0] if ids else ""
    calls = sorted({ctx._txt(n) for n in _walk(ch) if n.type in ("identifier", "field_identifier")})
    return recv, calls


def _inspect_go_func(ctx: _GoParseCtx, ch) -> None:
    nm_n, body_n = ch.child_by_field_name("name"), ch.child_by_field_name("body")
    nm = ctx._txt(nm_n) if nm_n else "anon"
    if body_n and (body_n.end_point[0] - body_n.start_point[0] >= 2):
        ctx.collapse.append((body_n.start_byte, body_n.end_byte))
    cc, h = _cc_and_hash(ch, ctx.raw)
    recv, icalls = _go_receiver_and_calls(ctx, ch)
    full_nm = f"{recv}.{nm}" if recv else nm
    ctx.info.symbols.append(GoSymbol(
        kind="method" if ch.type == "method_declaration" else "func",
        name=full_nm, lineno=ch.start_point[0] + 1, end_lineno=ch.end_point[0] + 1,
        exported=nm[:1].isupper(), complexity=cc, norm_ast_hash=h, receiver=recv, inner_calls=icalls,
    ))


def _inspect_go_type_decl(ctx: _GoParseCtx, ch) -> None:
    for spec in ch.children:
        if spec.type != "type_spec":
            continue
        nm_n, tp_n = spec.child_by_field_name("name"), spec.child_by_field_name("type")
        if nm_n and tp_n:
            nm = ctx._txt(nm_n)
            ctx.info.symbols.append(GoSymbol(
                kind="interface" if "interface" in tp_n.type else "struct",
                name=nm, lineno=spec.start_point[0] + 1, end_lineno=spec.end_point[0] + 1, exported=nm[:1].isupper(),
            ))


def _inspect_go_top(ctx: _GoParseCtx, ch) -> None:
    if ch.type == "package_clause":
        ctx.info.package = ctx._txt(ch).replace("package", "").strip()
    elif ch.type == "import_declaration":
        for sub in _walk(ch):
            if sub.type == "interpreted_string_literal":
                imp = ctx._txt(sub).strip('"')
                ctx.info.imports_raw.append(imp)
                ctx.info.resolved_deps.extend(_resolve_go_import(ctx, imp))
    elif ch.type in ("function_declaration", "method_declaration"):
        _inspect_go_func(ctx, ch)
    elif ch.type == "type_declaration":
        _inspect_go_type_decl(ctx, ch)


def parse_go_file(root: pathlib.Path, path: pathlib.Path) -> GoFileInfo:
    rel = str(path.relative_to(root)).replace("\\", "/")
    raw = path.read_bytes()
    txt = raw.decode("utf-8", errors="ignore")
    role = "GO_Test" if rel.endswith("_test.go") else ("GO_Cmd" if "/cmd/" in f"/{rel}" else "GO_Pkg")
    info = GoFileInfo(rel_path=rel, package="main", lines=len(txt.splitlines()), role=role)

    ctx = _GoParseCtx(root=root, path=path, raw=raw, mod_prefix=_read_go_mod_prefix(root), info=info)
    for ch in _parser().parse(raw).root_node.children:
        _inspect_go_top(ctx, ch)

    for idx, ln in enumerate(txt.splitlines(), 1):
        info.env_vars.extend((em.group(1), idx) for em in _GO_ENV_RE.finditer(ln))
        info.routes.extend((rm.group(1).upper(), rm.group(2), idx) for rm in _GO_ROUTE_RE.finditer(ln))

    buf = bytearray()
    cur = 0
    for s, e in sorted(ctx.collapse):
        if s >= cur:
            buf.extend(raw[cur:s] + b"{ /* ... */ }")
            cur = e
    buf.extend(raw[cur:])
    info.skeleton = buf.decode("utf-8", errors="ignore") if ctx.collapse else txt
    info.resolved_deps = sorted(set(info.resolved_deps))
    return info
