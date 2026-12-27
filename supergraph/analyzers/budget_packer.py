from __future__ import annotations

import re
from xml.sax.saxutils import escape

from supergraph.analyzers.ai_scaffolding import number_lines
from supergraph.analyzers.cohesion import extract_surgical_function_slice
from supergraph.analyzers.external_tools import ToolCheckResult
from supergraph.graph.builder import RepoSupergraph

_ERR_LINE_RE = re.compile(r"^([^\s:(]+)(?::(\d+)|\s*\((\d+),)")


def _cdata(code: str) -> str:
    safe = code.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[\n{number_lines(safe)}\n]]>"


def _resolve_error_rel_path(sg: RepoSupergraph, raw_path: str) -> str | None:
    norm = raw_path.strip().replace("\\", "/")
    if norm in sg.digraph:
        return norm
    for prefix in ("apps/web/", "apps/backend/", "src/"):
        cand = prefix + norm.lstrip("./")
        if cand in sg.digraph:
            return cand
    return None


def extract_error_lines_from_tools(sg: RepoSupergraph, tools: list[ToolCheckResult]) -> dict[str, list[int]]:
    """Parse ruff / tsc / go vet stdout into {rel_path: [line_numbers]} for Error-Pinned packing."""
    out: dict[str, list[int]] = {}
    for tc in tools:
        if tc.exit_code == 0 or "vulture" in tc.tool:
            continue
        for ln in tc.output.splitlines():
            m = _ERR_LINE_RE.match(ln.strip())
            if not m:
                continue
            rel = _resolve_error_rel_path(sg, m.group(1))
            line_no = int(m.group(2) or m.group(3) or 1)
            if rel:
                out.setdefault(rel, []).append(line_no)
    return {k: sorted(set(v)) for k, v in out.items()}


def extract_error_window(sg: RepoSupergraph, rel_path: str, err_lines: list[int], radius: int = 28) -> str:
    """Extract top imports + ±radius lines around each linter error."""
    lines = (sg.cfg.root / rel_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    total = len(lines)
    if total <= 220:
        return "\n".join(lines)
    spans: list[tuple[int, int]] = [(1, min(total, 30))]
    for el in err_lines:
        spans.append((max(1, el - radius), min(total, el + radius)))
    merged: list[tuple[int, int]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1] + 3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    pref = "#" if rel_path.endswith(".py") else "//"
    return "\n\n".join(f"{pref} --- lines {s}..{e} ---\n" + "\n".join(lines[s - 1:e]) for s, e in merged)


def _node_priority(path: str, depth: int, err_map: dict[str, list[int]]) -> tuple[int, int, str]:
    if path in err_map:
        return (0, depth, path)
    if depth == 0:
        return (1, 0, path)
    if depth == 1:
        return (2, 1, path)
    return (3 + depth, depth, path)


def _pick_candidate_body(sg: RepoSupergraph, path: str, depth: int, err_map: dict[str, list[int]], surgical_fns: dict[str, str]) -> tuple[str, str]:
    fn_only = surgical_fns.get(path)
    if fn_only:
        sliced = extract_surgical_function_slice(sg, path, fn_only)
        if sliced:
            return f"function-slice:{fn_only}", sliced
    if path in err_map:
        return "error-pinned", extract_error_window(sg, path, err_map[path])
    if depth == 0:
        return "full", (sg.cfg.root / path).read_text(encoding="utf-8", errors="ignore")
    if depth == 1:
        raw = (sg.cfg.root / path).read_text(encoding="utf-8", errors="ignore")
        if len(raw.splitlines()) <= 200:
            return "full", raw
    return "skeleton", sg.unit_skeleton(path)


def pack_code_context_smart(
    sg: RepoSupergraph,
    depths: dict[str, int],
    err_map: dict[str, list[int]],
    surgical_fns: dict[str, str],
    budget_bytes: int,
) -> tuple[list[str], dict[str, str]]:
    """Priority knapsack packer: fits error-pinned & seed code first, then skeletons, strictly within budget_bytes."""
    candidates = [
        (p, d) for p, d in depths.items()
        if not sg.cfg.is_barrel_path(p) and (p in sg.ts_files or p in sg.py_files or p in sg.go_files)
    ]
    candidates.sort(key=lambda item: _node_priority(item[0], item[1], err_map))

    xml_entries: list[str] = []
    modes_used: dict[str, str] = {}
    used = 0

    for path, d in candidates:
        mode, body = _pick_candidate_body(sg, path, d, err_map, surgical_fns)
        tag = f'    <file path="{escape(path)}" depth="{d}" mode="{escape(mode)}">{_cdata(body)}</file>'
        sz = len(tag.encode("utf-8"))
        if used + sz <= budget_bytes or mode == "error-pinned":
            xml_entries.append(tag)
            modes_used[path] = mode
            used += sz
            continue
        skel = sg.unit_skeleton(path)
        skel_tag = f'    <file path="{escape(path)}" depth="{d}" mode="skeleton">{_cdata(skel)}</file>'
        skel_sz = len(skel_tag.encode("utf-8"))
        if skel and used + skel_sz <= budget_bytes:
            xml_entries.append(skel_tag)
            modes_used[path] = "skeleton"
            used += skel_sz
        else:
            modes_used[path] = "omitted-by-budget"

    return xml_entries, modes_used
