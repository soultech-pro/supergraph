from __future__ import annotations

import ast
import pathlib
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.mission_pack import run_blast_verification
from supergraph.graph.builder import RepoSupergraph, build_repo_supergraph

_SKIP_TAG_WORDS = frozenset({"run", "build", "emit", "check", "cmd"})


@dataclass(frozen=True)
class SplitRequest:
    rel_path: str
    cluster_idx: int = 2
    apply: bool = False


def _derive_submodule_path(rel_path: str, cluster_syms: list[str]) -> pathlib.Path:
    p = pathlib.Path(rel_path)
    stem_words = set(p.stem.lower().split("_"))
    pub = [s for s in cluster_syms if not s.startswith("_")]
    lead = (pub[0] if pub else cluster_syms[0]).lstrip("_")
    tokens = [w for w in lead.lower().split("_") if w not in _SKIP_TAG_WORDS and w not in stem_words]
    tag = "_".join(tokens[:2]) if tokens else "part2"
    return p.with_name(f"{p.stem}_{tag}{p.suffix}")


def _py_top_def_spans(tree: ast.Module) -> dict[str, tuple[int, int]]:
    spans: dict[str, tuple[int, int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            spans[node.name] = (start, getattr(node, "end_lineno", node.lineno))
    return spans


def _py_all_import_lines(tree: ast.Module) -> set[int]:
    out: set[int] = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out.update(range(node.lineno, getattr(node, "end_lineno", node.lineno) + 1))
    return out


def _py_import_lines(tree: ast.Module, lines: list[str], needed_ids: set[str]) -> list[str]:
    kept: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            kept.append(lines[node.lineno - 1])
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound = {a.asname or a.name.split(".")[0] for a in node.names}
            if bound & needed_ids:
                kept.append("\n".join(lines[node.lineno - 1:getattr(node, "end_lineno", node.lineno)]))
    return kept


def _assign_target_names(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.Assign):
        return {t.id for t in node.targets if isinstance(t, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _py_const_spans(tree: ast.Module, lines: list[str], cluster_ids: set[str], remain_ids: set[str]) -> tuple[list[str], set[int]]:
    copied_blocks: list[str] = []
    exclusive_lines: set[int] = set()
    for node in tree.body:
        names = _assign_target_names(node)
        if names and (names & cluster_ids):
            s0, s1 = node.lineno, getattr(node, "end_lineno", node.lineno)
            copied_blocks.append("\n".join(lines[s0 - 1:s1]))
            if not (names & remain_ids):
                exclusive_lines.update(range(s0, s1 + 1))
    return copied_blocks, exclusive_lines


def _extract_chosen_py_blocks(lines: list[str], def_spans: dict[str, tuple[int, int]], cluster_syms: list[str]) -> tuple[list[str], set[int], list[str]]:
    chosen = sorted((s for s in cluster_syms if s in def_spans), key=lambda x: def_spans[x][0])
    fn_drop = {ln for s in chosen for ln in range(def_spans[s][0], def_spans[s][1] + 1)}
    fn_blocks = ["\n".join(lines[def_spans[s][0] - 1:def_spans[s][1]]) for s in chosen]
    return chosen, fn_drop, fn_blocks


def _format_py_reexport(sub_rel: str, chosen: list[str]) -> str:
    pub = [s for s in chosen if not s.startswith("_")]
    exported = pub if pub else chosen[:1]
    mod_dot = sub_rel[:-3].replace("/", ".")
    return f"from {mod_dot} import " + ", ".join(f"{s} as {s}" for s in exported)


def _ids_in(text: str) -> set[str]:
    return set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", text))


def _plan_python_split(sub_rel: str, src: str, cluster_syms: list[str]) -> tuple[str, str, list[str]]:
    tree = ast.parse(src)
    lines = src.splitlines()
    chosen, fn_drop, fn_blocks = _extract_chosen_py_blocks(lines, _py_top_def_spans(tree), cluster_syms)
    all_imps = _py_all_import_lines(tree)
    prelim_rem = "\n".join(ln for idx, ln in enumerate(lines, 1) if idx not in (fn_drop | all_imps))

    cluster_ids = _ids_in("\n\n".join(fn_blocks))
    const_blocks, excl_const = _py_const_spans(tree, lines, cluster_ids, _ids_in(prelim_rem))
    sub_imps = _py_import_lines(tree, lines, cluster_ids | _ids_in("\n".join(const_blocks)))
    sub_body = "\n\n".join(p for p in ("\n".join(sub_imps), *const_blocks, *fn_blocks) if p).strip() + "\n"

    rem_body = "\n".join(ln for idx, ln in enumerate(lines, 1) if idx not in (fn_drop | excl_const | all_imps)).strip()
    orig_imps = _py_import_lines(tree, lines, _ids_in(rem_body))
    reexp = _format_py_reexport(sub_rel, chosen)
    orig_after = re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in ("\n".join(orig_imps), rem_body, reexp) if p).strip() + "\n")
    return orig_after, sub_body, chosen


def _extract_ts_blocks(lines: list[str], sym_map: dict[str, tuple[int, int, bool]]) -> tuple[list[str], set[int], list[str]]:
    chosen = sorted(sym_map, key=lambda k: sym_map[k][0])
    drop = {ln for s in chosen for ln in range(sym_map[s][0], sym_map[s][1] + 1)}
    blocks: list[str] = []
    for s in chosen:
        blk = "\n".join(lines[sym_map[s][0] - 1:sym_map[s][1]])
        blocks.append(blk if blk.lstrip().startswith("export ") else f"export {blk}")
    return chosen, drop, blocks


def _ts_cluster_imports(lines: list[str], cluster_ids: set[str]) -> list[str]:
    return [ln for ln in lines[:60] if ln.startswith("import ") and (_ids_in(ln) & cluster_ids)]


def _ts_reexport_line(sub_rel: str, chosen: list[str], sym_map: dict[str, tuple[int, int, bool]]) -> str:
    exp_names = [s for s in chosen if sym_map[s][2]] or chosen[:1]
    return f"export {{ {', '.join(exp_names)} }} from './{pathlib.Path(sub_rel).stem}';"


def _plan_ts_split(tf, sub_rel: str, src: str, cluster_syms: list[str]) -> tuple[str, str, list[str]]:
    lines = src.splitlines()
    sym_map = {s.name: (s.lineno, s.end_lineno, s.exported) for s in tf.symbols if s.name in cluster_syms}
    chosen, drop_lines, blocks = _extract_ts_blocks(lines, sym_map)
    imp_lines = _ts_cluster_imports(lines, _ids_in("\n".join(blocks)))
    sub_body = "\n\n".join(p for p in ("\n".join(imp_lines), *blocks) if p) + "\n"
    reexp = _ts_reexport_line(sub_rel, chosen, sym_map)
    kept = [ln for i, ln in enumerate(lines, 1) if i not in drop_lines]
    return "\n".join(kept).rstrip() + f"\n{reexp}\n", sub_body, chosen


def _write_and_verify_split(sg: RepoSupergraph, rel_p: str, sub_rel: str, orig_after: str, sub_body: str) -> bool:
    orig_fp, sub_fp = sg.cfg.root / rel_p, sg.cfg.root / sub_rel
    backup = orig_fp.read_bytes()
    orig_fp.write_text(orig_after, encoding="utf-8")
    sub_fp.write_text(sub_body, encoding="utf-8")
    sg_after = build_repo_supergraph(sg.cfg)
    _, _, ok = run_blast_verification(sg_after, [rel_p, sub_rel], "split_guard", ratchet=True)
    if not ok:
        orig_fp.write_bytes(backup)
        sub_fp.unlink(missing_ok=True)
    return ok


def _top_level_clusters(sg: RepoSupergraph, rel_path: str) -> list[list[str]]:
    out: list[list[str]] = []
    for cl in compute_split_clusters(sg, rel_path):
        top = [s for s in cl if "." not in s]
        if top:
            out.append(top)
    return out


def run_monolith_split(sg: RepoSupergraph, req: SplitRequest) -> tuple[str, list[str]]:
    """Automated LCOM4 AST Monolith Decomposer with import slicing, zero-breakage re-exports & blast rollback."""
    valid = _top_level_clusters(sg, req.rel_path)
    if len(valid) < 2 or not (1 <= req.cluster_idx <= len(valid)):
        return f'<supergraph_split target="{escape(req.rel_path)}" status="skipped" reason="fewer than 2 top-level clusters"/>\n', ["No splittable top-level LCOM4 cluster found."]

    chosen_cl = valid[req.cluster_idx - 1]
    sub_rel = str(_derive_submodule_path(req.rel_path, chosen_cl)).replace("\\", "/")
    src = (sg.cfg.root / req.rel_path).read_text(encoding="utf-8")
    orig_after, sub_body, moved = _plan_python_split(sub_rel, src, chosen_cl) if req.rel_path.endswith(".py") else _plan_ts_split(sg.ts_files[req.rel_path], sub_rel, src, chosen_cl)

    status = "preview"
    if req.apply:
        status = "applied_and_verified" if _write_and_verify_split(sg, req.rel_path, sub_rel, orig_after, sub_body) else "rolled_back_on_verify_failure"

    out = [
        f'<supergraph_split target="{escape(req.rel_path)}" new_submodule="{escape(sub_rel)}" status="{status}" moved_symbols="{len(moved)}" orig_lines_after="{len(orig_after.splitlines())}" sub_lines="{len(sub_body.splitlines())}">',
        f'  <extracted_symbols>{escape(", ".join(moved))}</extracted_symbols>',
        "</supergraph_split>\n",
    ]
    col = "green" if status in ("preview", "applied_and_verified") else "red"
    return "\n".join(out), [f"Status: [bold {col}]{status}[/bold {col}] · Extracted [bold]{len(moved)}[/bold] symbols -> [bold cyan]{sub_rel}[/bold cyan] ({len(sub_body.splitlines())}L)"]
