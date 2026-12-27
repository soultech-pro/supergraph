from __future__ import annotations
import difflib
import pathlib
import re
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape
from supergraph.analyzers.cohesion import compute_split_clusters
from supergraph.analyzers.refactor_advisor import build_file_refactor_blueprint
from supergraph.analyzers.tool_orchestrator import render_structural_file_diff
from supergraph.graph.builder import RepoSupergraph

_BLOCK_RE = re.compile(
    r"<<<FILE\s+([^\n]+)\n<<<SEARCH\n(.*?)\n===\n(.*?)\n>>>",
    re.DOTALL,
)

def build_task_split_xml(sg: RepoSupergraph, rel_path: str) -> tuple[str, list[str]]:
    """Break a large file into ordered, independent micro-refactoring tasks using LCOM4 & hook affinity."""
    bp = build_file_refactor_blueprint(sg, rel_path)
    clusters = compute_split_clusters(sg, rel_path)
    tasks: list[tuple[str, str, list[str]]] = []

    for sug in bp.suggestions:
        tasks.append((sug.kind, sug.title, sug.members))
    if not tasks and len(clusters) > 1:
        for i, cl in enumerate(clusters[:5], 1):
            tasks.append(("SPLIT_CLUSTER", f"Extract cohesive cluster #{i} ({len(cl)} symbols)", cl))

    out = [f'<supergraph_task_split file="{escape(rel_path)}" lines="{bp.lines}" micro_tasks="{len(tasks)}">']
    for idx, (kind, title, members) in enumerate(tasks, 1):
        out.append(f'  <micro_task step="{idx}" kind="{kind}" title="{escape(title)}" members="{escape(", ".join(members[:12]))}"/>')
    out.append("</supergraph_task_split>\n")
    summary = [f"File: [bold cyan]{rel_path}[/bold cyan] ({bp.lines}L) · Generated Micro-Tasks: [bold green]{len(tasks)}[/bold green]"]
    return "\n".join(out), summary

_LINE_NUM_PREF_RE = re.compile(r"^\s*\d{3,5}\|\s?")

def _clean_patch_chunk(text: str) -> str:
    lines = text.splitlines()
    non_empty = [ln for ln in lines if ln.strip()]
    if non_empty and all(_LINE_NUM_PREF_RE.match(ln) for ln in non_empty):
        return "\n".join(_LINE_NUM_PREF_RE.sub("", ln, count=1) for ln in lines)
    return text

def _reindent_replacement(rep_txt: str, file_first: str, search_first: str) -> list[str]:
    f_pad = len(file_first) - len(file_first.lstrip(" "))
    s_pad = len(search_first) - len(search_first.lstrip(" "))
    delta = f_pad - s_pad
    out: list[str] = []
    for ln in rep_txt.splitlines():
        if not ln.strip() or delta == 0:
            out.append(ln)
        elif delta > 0:
            out.append((" " * delta) + ln)
        else:
            trim = min(abs(delta), len(ln) - len(ln.lstrip(" ")))
            out.append(ln[trim:])
    return out

def _nonempty_indexed(lines: list[str]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for idx, ln in enumerate(lines):
        st = ln.strip()
        if st:
            out.append((idx, st))
    return out

def _find_fuzzy_spans(c_lines: list[str], s_norm: list[str]) -> list[tuple[int, int]]:
    nz = _nonempty_indexed(c_lines)
    win = len(s_norm)
    hits: list[tuple[int, int]] = []
    for i in range(len(nz) - win + 1):
        if [item[1] for item in nz[i:i + win]] == s_norm:
            hits.append((nz[i][0], nz[i + win - 1][0]))
    return hits

def _first_nonempty_line(text: str) -> str:
    for ln in text.splitlines():
        if ln.strip():
            return ln
    return ""

def _fuzzy_window_replace(cur: str, s_txt: str, r_txt: str) -> tuple[str | None, str]:
    s_norm = [item[1] for item in _nonempty_indexed(s_txt.splitlines())]
    if not s_norm:
        return None, "empty SEARCH block"
    c_lines = cur.splitlines()
    hits = _find_fuzzy_spans(c_lines, s_norm)
    if len(hits) != 1:
        reason = "SEARCH block not found" if not hits else f"ambiguous fuzzy match ({len(hits)} occurrences)"
        return None, reason
    l0, l1 = hits[0]
    rep_lines = _reindent_replacement(r_txt, c_lines[l0], _first_nonempty_line(s_txt))
    trailing = "\n" if cur.endswith("\n") else ""
    return "\n".join(c_lines[:l0] + rep_lines + c_lines[l1 + 1:]) + trailing, f"fuzzy@L{l0 + 1}"

def _extract_anchor_bounds(raw_s: str) -> tuple[int, int] | None:
    nums = [int(m.group(1)) for ln in raw_s.splitlines() if (m := re.match(r"^\s*(\d{3,5})\|", ln))]
    return (min(nums), max(nums)) if len(nums) >= 2 else None

def _anchor_line_replace(cur: str, raw_s: str, clean_s: str, clean_r: str) -> tuple[str | None, str]:
    bounds = _extract_anchor_bounds(raw_s)
    c_lines = cur.splitlines()
    if not bounds or bounds[1] > len(c_lines) or bounds[0] < 1:
        return None, "SEARCH block not found"
    l0, l1 = bounds[0] - 1, bounds[1] - 1
    window_txt = "\n".join(ln.strip() for ln in c_lines[l0:l1 + 1] if ln.strip())
    search_txt = "\n".join(ln.strip() for ln in clean_s.splitlines() if ln.strip())
    ratio = difflib.SequenceMatcher(None, window_txt, search_txt).ratio()
    if ratio < 0.72:
        return None, f"SEARCH block not found (line-anchor L{bounds[0]}..L{bounds[1]} similarity {ratio:.2f} < 0.72)"
    rep_lines = _reindent_replacement(clean_r, c_lines[l0], _first_nonempty_line(clean_s))
    trailing = "\n" if cur.endswith("\n") else ""
    return "\n".join(c_lines[:l0] + rep_lines + c_lines[l1 + 1:]) + trailing, f"line-anchor@L{bounds[0]}-{bounds[1]}"

def _match_and_replace_one(cur: str, raw_s: str, raw_r: str, fuzzy: bool = True) -> tuple[str | None, str]:
    s_txt, r_txt = _clean_patch_chunk(raw_s), _clean_patch_chunk(raw_r)
    exact_cnt = cur.count(s_txt)
    if exact_cnt == 1:
        return cur.replace(s_txt, r_txt, 1), "exact"
    if exact_cnt > 1 or not fuzzy:
        return None, ("SEARCH block not found (exact mode)" if exact_cnt == 0 else f"ambiguous exact match ({exact_cnt} occurrences)")
    f_res, f_msg = _fuzzy_window_replace(cur, s_txt, r_txt)
    return (f_res, f_msg) if f_res is not None else _anchor_line_replace(cur, raw_s, s_txt, r_txt)

def _render_staged_diffs(repo_root: pathlib.Path, staged: dict[pathlib.Path, str]) -> None:
    fallback_diffs = [
        "\n".join(difflib.unified_diff(
            fpath.read_text(encoding="utf-8").splitlines(), new_c.splitlines(),
            fromfile=f"a/{fpath.relative_to(repo_root)}", tofile=f"b/{fpath.relative_to(repo_root)}", lineterm=""
        ))
        for fpath, new_c in staged.items() if not render_structural_file_diff(fpath, new_c)
    ]
    render_patch_diff(fallback_diffs)

def apply_search_replace_blocks(repo_root: pathlib.Path, patch_text: str, dry_run: bool = False, show_diff: bool = False, fuzzy: bool = True) -> tuple[bool, list[str]]:
    """Transactionally apply <<<FILE / <<<SEARCH / === / >>> blocks (exact + indent-aware fuzzy)."""
    blocks = _BLOCK_RE.findall(patch_text)
    if not blocks:
        return False, ["No valid <<<FILE ... <<<SEARCH ... === ... >>> blocks found in input."]

    staged: dict[pathlib.Path, str] = {}
    modes: list[str] = []
    for raw_rel, search_txt, replace_txt in blocks:
        fpath = (repo_root / raw_rel.strip()).resolve()
        if not fpath.is_file():
            return False, [f"File not found: {raw_rel.strip()} (0 files modified)"]
        cur = staged.get(fpath, fpath.read_text(encoding="utf-8"))
        updated, status = _match_and_replace_one(cur, search_txt, replace_txt, fuzzy=fuzzy)
        if updated is None:
            return False, [f"{status} in {raw_rel.strip()} (transaction aborted, 0 files modified)"]
        staged[fpath] = updated
        modes.append(status)

    if show_diff or dry_run:
        _render_staged_diffs(repo_root, staged)
    if not dry_run:
        for fpath, new_content in staged.items():
            fpath.write_text(new_content, encoding="utf-8")
    verb = "Validated (dry-run)" if dry_run else "Applied"
    files_csv = ", ".join(str(p.relative_to(repo_root)) for p in staged)
    return True, [f"{verb} {len(blocks)} block(s) [{', '.join(modes)}] across {len(staged)} file(s): {files_csv}"]

def read_patch_input(from_clip: bool, patch_file: pathlib.Path | None) -> str:
    if from_clip:
        cmd = ["wl-paste"] if shutil.which("wl-paste") else ["xclip", "-o", "-selection", "clipboard"]
        return subprocess.run(cmd, capture_output=True, text=True).stdout
    if patch_file is not None:
        return patch_file.read_text(encoding="utf-8")
    return sys.stdin.read()

def render_patch_diff(diffs: list[str]) -> None:
    joined = "\n".join(diffs)
    if not joined.strip():
        return
    delta_bin = shutil.which("delta")
    if delta_bin and sys.stdout.isatty():
        subprocess.run([delta_bin, "--paging=never", "--line-numbers"], input=joined, text=True)
    else:
        print(joined)

from supergraph.analyzers.workflows_blueprint_xml import build_blueprint_xml as build_blueprint_xml
