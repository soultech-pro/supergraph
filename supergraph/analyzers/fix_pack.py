from __future__ import annotations

import re
from xml.sax.saxutils import escape

from supergraph.analyzers.budget_packer import extract_error_lines_from_tools, extract_error_window
from supergraph.analyzers.external_tools import ToolCheckResult, run_external_checks
from supergraph.graph.builder import RepoSupergraph

_PY_TRACE_RE = re.compile(r'File "([^"]+)", line (\d+)')
_GENERIC_LOC_RE = re.compile(r'([A-Za-z0-9_./\\-]+\.(?:py|tsx?|jsx?|go))(?::(\d+)|\((\d+),)')


def _cdata(text: str) -> str:
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[\n{safe}\n]]>"


def _resolve_rel(sg: RepoSupergraph, raw_path: str) -> str | None:
    norm = raw_path.strip().replace("\\", "/")
    root_str = str(sg.cfg.root).replace("\\", "/").rstrip("/") + "/"
    if norm.startswith(root_str):
        norm = norm[len(root_str):]
    if norm in sg.digraph:
        return norm
    for pref in ("apps/web/", "apps/backend/", "src/"):
        cand = pref + norm.lstrip("./")
        if cand in sg.digraph:
            return cand
    return None


def parse_traceback_error_map(sg: RepoSupergraph, log_text: str) -> dict[str, list[int]]:
    """Extract {rel_path: [line_numbers]} from Python tracebacks, Vitest/TS stacks, or Go logs."""
    out: dict[str, list[int]] = {}
    for ln in log_text.splitlines():
        for m in _PY_TRACE_RE.finditer(ln):
            rel = _resolve_rel(sg, m.group(1))
            if rel:
                out.setdefault(rel, []).append(int(m.group(2)))
        for m in _GENERIC_LOC_RE.finditer(ln):
            rel = _resolve_rel(sg, m.group(1))
            if rel:
                out.setdefault(rel, []).append(int(m.group(2) or m.group(3) or 1))
    return {k: sorted(set(v)) for k, v in out.items()}


def _node_skeleton(sg: RepoSupergraph, path: str) -> str:
    if path in sg.ts_files:
        return sg.ts_files[path].skeleton
    if path in sg.py_files:
        return sg.py_files[path].skeleton
    return sg.go_files[path].skeleton if path in sg.go_files else ""


def _collect_neighbor_skeletons(sg: RepoSupergraph, err_files: list[str], limit: int = 8) -> list[tuple[str, str]]:
    seen = set(err_files)
    neighbors: list[tuple[str, str]] = []
    for ef in err_files:
        if ef not in sg.digraph:
            continue
        for dep in sorted(sg.digraph.successors(ef)):
            if dep in seen or sg.cfg.is_barrel_path(dep):
                continue
            skel = _node_skeleton(sg, dep)
            if skel:
                seen.add(dep)
                neighbors.append((dep, skel))
                if len(neighbors) >= limit:
                    return neighbors
    return neighbors


def _emit_error_sources(tools: list[ToolCheckResult], log_text: str | None) -> list[str]:
    out = ["  <error_diagnostics>"]
    if log_text is not None:
        trimmed = "\n".join(log_text.splitlines()[-80:])
        out.append(f'    <source name="stdin_or_log">{_cdata(trimmed)}</source>')
    for tc in tools:
        if tc.exit_code != 0 and "vulture" not in tc.tool:
            out.append(f'    <source name="{escape(tc.tool)}" exit_code="{tc.exit_code}">{_cdata(tc.output)}</source>')
    out.append("  </error_diagnostics>")
    return out


def build_fix_pack_xml(sg: RepoSupergraph, log_text: str | None = None, radius: int = 28) -> tuple[str, list[str]]:
    """Build an ultra-compact XML packet containing ONLY broken files + error windows + direct import skeletons."""
    tools: list[ToolCheckResult] = []
    if log_text is not None:
        err_map = parse_traceback_error_map(sg, log_text)
        source_label = "traceback"
    else:
        tools = run_external_checks(sg.cfg, sg.py_files)
        err_map = extract_error_lines_from_tools(sg, tools)
        source_label = "linters"

    err_files = sorted(err_map.keys())
    neighbors = _collect_neighbor_skeletons(sg, err_files)

    out = [f'<supergraph_fix_pack source="{source_label}" broken_files="{len(err_files)}" context_skeletons="{len(neighbors)}">']
    out.append("  <ai_instructions>Minimal Bug-Fix Packet. Fix every error listed in &lt;error_diagnostics&gt; using the exact code windows in &lt;broken_files&gt; and signatures in &lt;imported_skeletons&gt;.</ai_instructions>")
    out.extend(_emit_error_sources(tools, log_text))
    out.append("  <broken_files>")
    for path in err_files:
        lines_csv = ",".join(str(x) for x in err_map[path])
        win = extract_error_window(sg, path, err_map[path], radius=radius)
        out.append(f'    <file path="{escape(path)}" error_lines="{lines_csv}">{_cdata(win)}</file>')
    out.append("  </broken_files>")
    if neighbors:
        out.append("  <imported_skeletons>")
        for dep, skel in neighbors:
            out.append(f'    <file path="{escape(dep)}" mode="skeleton">{_cdata(skel)}</file>')
        out.append("  </imported_skeletons>")
    out.append("</supergraph_fix_pack>\n")

    summary = [
        f"Source: [bold cyan]{source_label}[/bold cyan] · Broken Files: [bold red]{len(err_files)}[/bold red] · Context Skeletons: [bold]{len(neighbors)}[/bold]",
        f"Files: [white]{', '.join(err_files[:5]) or 'None (all clean!)'}[/white]",
    ]
    return "\n".join(out), summary
