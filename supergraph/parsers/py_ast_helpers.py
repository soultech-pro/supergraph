from __future__ import annotations

import ast
import hashlib
import pathlib


def is_protocol_class(node: ast.ClassDef) -> bool:
    for b in node.bases:
        if isinstance(b, ast.Name) and b.id == "Protocol":
            return True
        if isinstance(b, ast.Attribute) and b.attr == "Protocol":
            return True
    return False


def is_pydantic_model(node: ast.ClassDef) -> bool:
    return any(isinstance(b, ast.Name) and b.id == "BaseModel" for b in node.bases)


def collect_calls_and_self(node: ast.AST) -> tuple[list[str], list[str], bool]:
    calls: set[str] = set()
    fields: set[str] = set()
    uses_self = False
    for ch in ast.walk(node):
        if isinstance(ch, ast.Attribute) and isinstance(ch.value, ast.Name) and ch.value.id == "self":
            uses_self = True
            fields.add(ch.attr)
        elif isinstance(ch, ast.Name):
            calls.add(ch.id)
            if ch.id == "self":
                uses_self = True
        elif isinstance(ch, ast.Call) and isinstance(ch.func, ast.Attribute):
            calls.add(ch.func.attr)
    return sorted(calls), sorted(fields), uses_self


def normalize_py_ast_hash(node: ast.AST) -> str:
    tokens: list[str] = []
    for ch in ast.walk(node):
        if isinstance(ch, ast.Name):
            tokens.append("ID")
        elif isinstance(ch, ast.arg):
            tokens.append("ARG")
        elif isinstance(ch, ast.Constant):
            tokens.append(f"C:{type(ch.value).__name__}")
        else:
            tokens.append(type(ch).__name__)
    return hashlib.sha1("|".join(tokens).encode("utf-8")).hexdigest()[:16]


def format_py_args(args: ast.arguments) -> str:
    items = [a.arg for a in args.posonlyargs + args.args]
    if args.vararg:
        items.append(f"*{args.vararg.arg}")
    items.extend(f"{a.arg}=*" for a in args.kwonlyargs)
    if args.kwarg:
        items.append(f"**{args.kwarg.arg}")
    return ", ".join(items)


def _format_fn_stub(node: ast.FunctionDef | ast.AsyncFunctionDef, indent: str = "") -> str:
    pref = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{indent}{pref} {node.name}({format_py_args(node.args)}){ret}: ..."


def _format_class_stub(node: ast.ClassDef) -> list[str]:
    bases = ", ".join(ast.unparse(b) for b in node.bases)
    out = [f"class {node.name}({bases}):" if bases else f"class {node.name}:"]
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(_format_fn_stub(item, "    "))
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            out.append(f"    {ast.unparse(item)}")
    if len(out) == 1:
        out.append("    ...")
    return out


def build_py_skeleton(tree: ast.Module) -> str:
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            lines.append(ast.unparse(node))
        elif isinstance(node, ast.ClassDef):
            lines.extend(_format_class_stub(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines.append(_format_fn_stub(node))
    return "\n".join(lines)


def _probe_candidate(root: pathlib.Path, cand: pathlib.Path) -> str | None:
    for p in (cand.with_suffix(".py"), cand / "__init__.py"):
        if p.is_file() and p.is_relative_to(root):
            return str(p.relative_to(root)).replace("\\", "/")
    return None


def _resolve_relative_import(root: pathlib.Path, file_path: pathlib.Path, mod_name: str, level: int) -> str | None:
    base_dir = file_path.parent
    for _ in range(level - 1):
        base_dir = base_dir.parent
    parts = mod_name.split(".") if mod_name else []
    return _probe_candidate(root, base_dir.joinpath(*parts))


def _resolve_absolute_import(root: pathlib.Path, search_bases: list[pathlib.Path], mod_name: str) -> str | None:
    parts = mod_name.split(".")
    for sb in search_bases:
        hit = _probe_candidate(root, sb.joinpath(*parts))
        if not hit and len(parts) > 1:
            hit = _probe_candidate(root, sb.joinpath(*parts[:-1]))
        if hit:
            return hit
    return None


def resolve_py_imports(root: pathlib.Path, file_path: pathlib.Path, raw_imports: list[tuple[str, int]]) -> list[str]:
    bases = [root, root / "apps/backend"]
    for parent in file_path.parents:
        if (parent / "src").is_dir() and parent not in bases:
            bases.append(parent)
    resolved: set[str] = set()
    for mod_name, level in raw_imports:
        hit = _resolve_relative_import(root, file_path, mod_name, level) if level > 0 else (
            _resolve_absolute_import(root, bases, mod_name) if mod_name else None
        )
        if hit:
            resolved.add(hit)
    return sorted(resolved)
