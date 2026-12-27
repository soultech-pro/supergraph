from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

_RS_ITEM_RE = re.compile(r"^\s*(pub\s+)?(?:async\s+)?(fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
_RS_USE_RE = re.compile(r"^\s*use\s+([^;]+);", re.MULTILINE)
_PRISMA_MODEL_RE = re.compile(r"^\s*model\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{([^}]*)\}", re.MULTILINE)
_SQL_TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([A-Za-z_][A-Za-z0-9_.]*)[`\"']?", re.IGNORECASE)
_SKIP_DIRS = frozenset({".git", "node_modules", "target", ".venv", ".supergraph"})


@dataclass
class RustModuleInfo:
    path: str
    items: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)


@dataclass
class SchemaModelInfo:
    path: str
    kind: str
    name: str
    fields: list[str] = field(default_factory=list)


def _iter_ext_files(root: pathlib.Path, exts: tuple[str, ...]) -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in exts and not (set(p.parts) & _SKIP_DIRS):
            out.append(p)
    return out


def parse_rust_files(root: pathlib.Path) -> list[RustModuleInfo]:
    out: list[RustModuleInfo] = []
    for fp in _iter_ext_files(root, (".rs",)):
        text = fp.read_text(encoding="utf-8", errors="ignore")
        rel = str(fp.relative_to(root)).replace("\\", "/")
        items = [f"{'pub ' if m.group(1) else ''}{m.group(2)}:{m.group(3)}" for m in _RS_ITEM_RE.finditer(text)]
        uses = [m.group(1).strip() for m in _RS_USE_RE.finditer(text)]
        out.append(RustModuleInfo(rel, items[:30], uses[:20]))
    return out


def parse_prisma_and_sql_schemas(root: pathlib.Path) -> list[SchemaModelInfo]:
    out: list[SchemaModelInfo] = []
    for fp in _iter_ext_files(root, (".prisma", ".sql")):
        text = fp.read_text(encoding="utf-8", errors="ignore")
        rel = str(fp.relative_to(root)).replace("\\", "/")
        if fp.suffix == ".prisma":
            for m in _PRISMA_MODEL_RE.finditer(text):
                flds = [ln.strip().split()[0] for ln in m.group(2).splitlines() if ln.strip() and not ln.strip().startswith(("//", "@@"))]
                out.append(SchemaModelInfo(rel, "prisma_model", m.group(1), flds[:25]))
        else:
            for m in _SQL_TABLE_RE.finditer(text):
                out.append(SchemaModelInfo(rel, "sql_table", m.group(1), []))
    return out


def run_rust_and_schema_scan(root: pathlib.Path) -> tuple[str, list[str]]:
    """Scan Rust (.rs) modules and Prisma/SQL (.prisma, .sql) schemas into Supergraph XML."""
    rs_mods = parse_rust_files(root)
    schemas = parse_prisma_and_sql_schemas(root)
    out = [f'<supergraph_polyglot_ext rust_files="{len(rs_mods)}" schema_models="{len(schemas)}">']
    for r in rs_mods[:40]:
        out.append(f'  <rust_module path="{escape(r.path)}" items="{escape(",".join(r.items[:10]))}" uses="{len(r.uses)}"/>')
    for s in schemas[:40]:
        out.append(f'  <schema_entity kind="{s.kind}" name="{escape(s.name)}" file="{escape(s.path)}" fields="{escape(",".join(s.fields[:12]))}"/>')
    out.append("</supergraph_polyglot_ext>\n")
    return "\n".join(out), [f"Rust Modules: [bold cyan]{len(rs_mods)}[/bold cyan] · Prisma/SQL Schemas: [bold green]{len(schemas)}[/bold green]"]
