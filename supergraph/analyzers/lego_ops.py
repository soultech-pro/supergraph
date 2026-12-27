from __future__ import annotations
import os
import pathlib
import re
from xml.sax.saxutils import escape
from supergraph.analyzers.mission_pack import run_blast_verification
from supergraph.graph.builder import RepoSupergraph, build_repo_supergraph

_IDENT_RE = re.compile(r"\b[a-zA-Z_][a-zA-Z0-9_]{2,}\b")
_STOP_TOKS = frozenset({"self", "return", "import", "from", "def", "class", "const", "export", "function", "true", "false", "none", "str", "int", "bool", "list", "dict", "any"})

def _module_shingles(sg: RepoSupergraph, path: str) -> set[str]:
    src = (sg.cfg.root / path).read_text(encoding="utf-8", errors="ignore")
    toks = {t.lower() for t in _IDENT_RE.findall(src) if t.lower() not in _STOP_TOKS}
    sym_kinds = {f"sym:{s.kind}:{getattr(s, 'params_count', 0)}" for s in sg.unit_symbols(path)}
    return toks | sym_kinds

def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return round(len(a & b) / len(a | b), 2)

def run_lego_unify(sg: RepoSupergraph, threshold: float = 0.55) -> tuple[str, list[str]]:
    """Detect structurally similar modules across different folders/domains for brick unification."""
    candidates = [
        p for p in sorted(sg.digraph.nodes())
        if "test" not in p.lower() and 20 <= sg.digraph.nodes[p].get("lines", 0) <= 260
    ]
    shingles = {p: _module_shingles(sg, p) for p in candidates}
    pairs: list[tuple[float, str, str]] = []
    for i, p1 in enumerate(candidates):
        par1 = pathlib.Path(p1).parent
        ext1 = pathlib.Path(p1).suffix
        for p2 in candidates[i + 1:]:
            if pathlib.Path(p2).suffix != ext1 or pathlib.Path(p2).parent == par1:
                continue
            sim = _jaccard(shingles[p1], shingles[p2])
            if sim >= threshold:
                pairs.append((sim, p1, p2))
    pairs.sort(key=lambda x: (-x[0], x[1], x[2]))

    out = [f'<supergraph_lego_unify threshold="{threshold}" candidates="{len(pairs)}">']
    for sim, p1, p2 in pairs[:20]:
        out.append(f'  <unify_pair similarity="{sim}" left="{escape(p1)}" right="{escape(p2)}"/>')
    out.append("</supergraph_lego_unify>\n")
    return "\n".join(out), [f"Unification Candidates (>={int(threshold * 100)}% similar): [bold cyan]{len(pairs)}[/bold cyan]"]

def _py_module_dot(rel_path: str) -> str:
    no_ext = rel_path.removesuffix(".py")
    return no_ext.removesuffix("/__init__").replace("/", ".")

def _ts_rel_import(from_file: str, to_file: str) -> str:
    rel = os.path.relpath(to_file, pathlib.Path(from_file).parent).replace("\\", "/")
    no_ext = re.sub(r"\.(?:tsx?|jsx?)$", "", rel)
    return no_ext if no_ext.startswith(".") else f"./{no_ext}"

def _rewrite_caller_text(caller_rel: str, old_rel: str, new_rel: str, text: str) -> str:
    if old_rel.endswith(".py") and caller_rel.endswith(".py"):
        old_mod, new_mod = _py_module_dot(old_rel), _py_module_dot(new_rel)
        return re.sub(rf"\b{re.escape(old_mod)}\b", new_mod, text)
    if not old_rel.endswith(".py") and not caller_rel.endswith(".py"):
        old_imp, new_imp = _ts_rel_import(caller_rel, old_rel), _ts_rel_import(caller_rel, new_rel)
        return text.replace(f"'{old_imp}'", f"'{new_imp}'").replace(f'"{old_imp}"', f'"{new_imp}"')
    return text

def _collect_move_rewrites(sg: RepoSupergraph, src_rel: str, dst_rel: str) -> dict[str, str]:
    rewrites: dict[str, str] = {}
    for caller in sorted(sg.digraph.predecessors(src_rel)):
        fp = sg.cfg.root / caller
        if not fp.is_file():
            continue
        raw = fp.read_text(encoding="utf-8", errors="ignore")
        patched = _rewrite_caller_text(caller, src_rel, dst_rel, raw)
        if patched != raw:
            rewrites[caller] = patched
    return rewrites

def _execute_verified_move(sg: RepoSupergraph, src_rel: str, dst_rel: str, rewrites: dict[str, str]) -> bool:
    src_fp, dst_fp = sg.cfg.root / src_rel, sg.cfg.root / dst_rel
    src_bytes = src_fp.read_bytes()
    backups = {c: (sg.cfg.root / c).read_bytes() for c in rewrites}
    dst_fp.parent.mkdir(parents=True, exist_ok=True)
    dst_fp.write_bytes(src_bytes)
    src_fp.unlink()
    for c, new_txt in rewrites.items():
        (sg.cfg.root / c).write_text(new_txt, encoding="utf-8")

    sg_after = build_repo_supergraph(sg.cfg)
    _, _, ok = run_blast_verification(sg_after, [dst_rel, *list(rewrites.keys())[:8]], "lego_move_guard", ratchet=True)
    if not ok:
        dst_fp.unlink(missing_ok=True)
        src_fp.write_bytes(src_bytes)
        for c, raw_b in backups.items():
            (sg.cfg.root / c).write_bytes(raw_b)
    return ok

def run_lego_move(sg: RepoSupergraph, src_rel: str, dst_rel: str, apply: bool = False) -> tuple[str, list[str]]:
    """Move a brick file across layers/domains, rewriting all caller imports with verify rollback."""
    clean_dst = dst_rel.replace("\\", "/").lstrip("./")
    if src_rel not in sg.digraph or not (sg.cfg.root / src_rel).is_file():
        return f'<supergraph_lego_move error="Source not found: {escape(src_rel)}"/>\n', [f"[red]Source not found:[/red] {src_rel}"]
    rewrites = _collect_move_rewrites(sg, src_rel, clean_dst)
    status = "preview"
    if apply:
        status = "moved_and_verified" if _execute_verified_move(sg, src_rel, clean_dst, rewrites) else "rolled_back_on_verify_failure"

    out = [f'<supergraph_lego_move src="{escape(src_rel)}" dst="{escape(clean_dst)}" status="{status}" rewritten_callers="{len(rewrites)}">']
    out.extend(f'  <caller_rewrite path="{escape(c)}"/>' for c in sorted(rewrites))
    out.append("</supergraph_lego_move>\n")
    col = "green" if status in ("preview", "moved_and_verified") else "red"
    return "\n".join(out), [f"Status: [bold {col}]{status}[/bold {col}] · [cyan]{src_rel}[/cyan] -> [cyan]{clean_dst}[/cyan] ({len(rewrites)} caller(s) updated)"]

from supergraph.analyzers.lego_ops_swap import run_lego_swap as run_lego_swap
