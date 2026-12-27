from __future__ import annotations

import ast
import pathlib
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from supergraph.config import SupergraphConfig


@dataclass
class FkColumnIssue:
    table: str
    column: str
    target: str
    file: str
    line: int


@dataclass
class SqlAuditReport:
    orm_tables: set[str] = field(default_factory=set)
    migrated_tables: set[str] = field(default_factory=set)
    unindexed_fks: list[FkColumnIssue] = field(default_factory=list)
    missing_migrations: list[str] = field(default_factory=list)


def _extract_str_constants(node: ast.AST) -> list[str]:
    out: list[str] = []
    for ch in ast.walk(node):
        if isinstance(ch, ast.Constant) and isinstance(ch.value, str):
            out.append(ch.value)
    return out


def _record_alembic_call(node: ast.Call, created: set[str], indexed: dict[str, set[str]]) -> None:
    if not isinstance(node.func, ast.Attribute) or not node.args:
        return
    fn = node.func.attr
    first = node.args[0]
    if fn == "create_table" and isinstance(first, ast.Constant):
        created.add(str(first.value))
    elif fn == "create_index" and len(node.args) >= 3 and isinstance(node.args[1], ast.Constant):
        cols = _extract_str_constants(node.args[2])
        if cols:
            indexed.setdefault(str(node.args[1].value), set()).add(cols[0])


def _scan_alembic_migrations(root: pathlib.Path) -> tuple[set[str], dict[str, set[str]]]:
    created_tables: set[str] = set()
    indexed_cols: dict[str, set[str]] = {}
    for p in sorted(root.rglob("migrations/versions/*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                _record_alembic_call(node, created_tables, indexed_cols)
    return created_tables, indexed_cols


def _has_inline_index_kw(call_node: ast.Call) -> bool:
    for kw in call_node.keywords:
        if kw.arg in ("index", "primary_key", "unique") and isinstance(kw.value, ast.Constant):
            return bool(kw.value.value)
    return False


def _find_fk_target(call_node: ast.Call) -> str | None:
    for sub in ast.walk(call_node):
        if isinstance(sub, ast.Call) and sub.args and "ForeignKey" in ast.unparse(sub.func):
            if isinstance(sub.args[0], ast.Constant):
                return str(sub.args[0].value)
    return None


def _leading_col_from_constraint(sub: ast.Call) -> str:
    fn_txt = ast.unparse(sub.func)
    if not any(k in fn_txt for k in ("Index", "UniqueConstraint", "PrimaryKeyConstraint")):
        return ""
    strs = _extract_str_constants(sub)
    if "Index" in fn_txt and len(strs) >= 2:
        return strs[1]
    return strs[0] if strs else ""


def _is_table_args_assign(item: ast.stmt) -> bool:
    if not isinstance(item, ast.Assign):
        return False
    return any(isinstance(t, ast.Name) and t.id == "__table_args__" for t in item.targets)


def _collect_table_args_indexed(cls_node: ast.ClassDef) -> set[str]:
    indexed: set[str] = set()
    for item in cls_node.body:
        if not _is_table_args_assign(item):
            continue
        for sub in ast.walk(item.value):  # type: ignore[attr-defined]
            if isinstance(sub, ast.Call):
                col = _leading_col_from_constraint(sub)
                if col:
                    indexed.add(col)
    return indexed


def _read_cls_tablename(cls_node: ast.ClassDef) -> str | None:
    for item in cls_node.body:
        if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant):
            if any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in item.targets):
                return str(item.value.value)
    return None


def _extract_col_call(item: ast.stmt) -> tuple[str | None, ast.Call | None]:
    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and isinstance(item.value, ast.Call):
        return item.target.id, item.value
    if isinstance(item, ast.Assign) and item.targets and isinstance(item.targets[0], ast.Name) and isinstance(item.value, ast.Call):
        return item.targets[0].id, item.value
    return None, None


def _inspect_orm_class(cls_node: ast.ClassDef, rel_file: str, mig_indexes: dict[str, set[str]], report: SqlAuditReport) -> None:
    tbl_name = _read_cls_tablename(cls_node)
    if not tbl_name:
        return
    report.orm_tables.add(tbl_name)
    covered = _collect_table_args_indexed(cls_node) | mig_indexes.get(tbl_name, set())

    for item in cls_node.body:
        col_name, call_val = _extract_col_call(item)
        if not col_name or not call_val:
            continue
        fk_target = _find_fk_target(call_val)
        if fk_target and col_name not in covered and not _has_inline_index_kw(call_val):
            report.unindexed_fks.append(FkColumnIssue(table=tbl_name, column=col_name, target=fk_target, file=rel_file, line=item.lineno))


def _scan_single_orm_file(cfg: SupergraphConfig, rel: str, mig_indexes: dict[str, set[str]], report: SqlAuditReport) -> None:
    src = (cfg.root / rel).read_text(encoding="utf-8", errors="ignore")
    if "__tablename__" not in src:
        return
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            _inspect_orm_class(node, rel, mig_indexes, report)


def run_sql_and_migration_audit(cfg: SupergraphConfig, py_paths: list[str]) -> SqlAuditReport:
    report = SqlAuditReport()
    mig_tables, mig_indexes = _scan_alembic_migrations(cfg.root)
    report.migrated_tables = mig_tables
    for rel in py_paths:
        if "migrations/" not in rel and "test" not in rel.lower():
            _scan_single_orm_file(cfg, rel, mig_indexes, report)
    if mig_tables:
        report.missing_migrations = sorted(report.orm_tables - mig_tables)
    return report


def emit_sql_audit_xml(rep: SqlAuditReport) -> str:
    out = [
        f'<supergraph_sql_audit orm_tables="{len(rep.orm_tables)}" migrated_tables="{len(rep.migrated_tables)}" '
        f'unindexed_foreign_keys="{len(rep.unindexed_fks)}" unmigrated_tables="{len(rep.missing_migrations)}">'
    ]
    for fk in rep.unindexed_fks:
        out.append(f'  <unindexed_fk table="{escape(fk.table)}" column="{escape(fk.column)}" references="{escape(fk.target)}" file="{escape(fk.file)}" line="{fk.line}"/>')
    for tbl in rep.missing_migrations:
        out.append(f'  <missing_migration table="{escape(tbl)}"/>')
    out.append("</supergraph_sql_audit>\n")
    return "\n".join(out)
