from __future__ import annotations

import pathlib
import shutil
import subprocess
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.analyzers.ai_scaffolding import LAYER_RANK
from supergraph.graph.builder import RepoSupergraph
from supergraph.workspace import git_dirty_nodes

_LAYER_TITLES = {
    1: "layer1_domain_dto_quarks",
    2: "layer2_repo_sdk_store",
    3: "layer3_usecase_atoms",
    4: "layer4_router_molecules",
    5: "layer5_organisms_templates",
    6: "layer6_screens_modules",
    7: "layer7_tests",
}


@dataclass(frozen=True)
class StackCommitGroup:
    order: int
    label: str
    files: list[str]


def _group_dirty_by_layer(sg: RepoSupergraph, dirty_files: list[str]) -> list[StackCommitGroup]:
    buckets: dict[int, list[str]] = {}
    for p in dirty_files:
        role = sg.digraph.nodes[p].get("role", "") if p in sg.digraph else ""
        rank = LAYER_RANK.get(role, 6)
        buckets.setdefault(rank, []).append(p)
    return [
        StackCommitGroup(idx, _LAYER_TITLES.get(rank, f"layer{rank}"), sorted(files))
        for idx, (rank, files) in enumerate(sorted(buckets.items()), 1)
    ]


def _commit_stack_group(root: pathlib.Path, grp: StackCommitGroup, prefix: str) -> bool:
    add_res = subprocess.run(["git", "add", "--", *grp.files], cwd=root, capture_output=True, text=True)
    if add_res.returncode != 0:
        return False
    msg = f"{prefix}({grp.label}): stacked micro-diff #{grp.order} ({len(grp.files)} files)"
    c_res = subprocess.run(["git", "commit", "-m", msg], cwd=root, capture_output=True, text=True)
    return c_res.returncode == 0


def run_stacked_diffs(sg: RepoSupergraph, prefix: str = "feat", apply: bool = False) -> tuple[str, list[str]]:
    """Meta-style Stacked Micro-Diffs: partition dirty files into bottom-up atomic layer commits."""
    dirty = git_dirty_nodes(sg)
    groups = _group_dirty_by_layer(sg, dirty)
    committed = 0
    out = [f'<supergraph_stack dirty_files="{len(dirty)}" stacks="{len(groups)}" applied="{str(apply).lower()}">']
    for grp in groups:
        ok = _commit_stack_group(sg.cfg.root, grp, prefix) if apply else True
        if apply and ok:
            committed += 1
        st = ("committed" if ok else "failed") if apply else "preview"
        out.append(f'  <stack_layer order="{grp.order}" label="{escape(grp.label)}" status="{st}" files="{len(grp.files)}">')
        out.extend(f'    <file path="{escape(f)}"/>' for f in grp.files)
        out.append("  </stack_layer>")
    out.append("</supergraph_stack>\n")

    verb = f"Committed {committed}/{len(groups)}" if apply else f"Planned {len(groups)}"
    return "\n".join(out), [f"{verb} atomic stack layer(s) across [bold cyan]{len(dirty)}[/bold cyan] dirty file(s)"]


def _list_worktrees(root: pathlib.Path) -> list[str]:
    res = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=root, capture_output=True, text=True)
    return [ln[9:].strip() for ln in res.stdout.splitlines() if ln.startswith("worktree ")]


def _sync_shared_supergraph_files(src_root: pathlib.Path, dst_root: pathlib.Path) -> None:
    for fname in (".supergraph-baseline.json", ".supergraph.toml"):
        src = src_root / fname
        if src.is_file() and not (dst_root / fname).exists():
            shutil.copy2(src, dst_root / fname)


def manage_worktree(root: pathlib.Path, action: str, name: str = "") -> tuple[str, list[str]]:
    """Create, list, or remove isolated git worktree sandboxes sharing Supergraph baseline/config."""
    resolved = root.resolve()
    if action == "list":
        wts = _list_worktrees(resolved)
        out = [f'<supergraph_worktrees count="{len(wts)}">', *(f'  <worktree path="{escape(w)}"/>' for w in wts), "</supergraph_worktrees>\n"]
        return "\n".join(out), [f"Active Worktrees: [bold cyan]{len(wts)}[/bold cyan]"]

    if not name:
        return '<supergraph_worktrees error="Pass a sandbox name for add/remove"/>\n', ["[red]Pass a sandbox name for add/remove[/red]"]

    wt_dir = resolved.parent / f"{resolved.name}-{name}"
    if action == "add":
        res = subprocess.run(["git", "worktree", "add", "-b", f"sg/{name}", str(wt_dir)], cwd=resolved, capture_output=True, text=True)
        if res.returncode == 0:
            _sync_shared_supergraph_files(resolved, wt_dir)
            return f'<supergraph_worktrees action="add" status="created" path="{escape(str(wt_dir))}" branch="sg/{escape(name)}"/>\n', [f"Created sandbox: [bold green]{wt_dir}[/bold green] (branch [cyan]sg/{name}[/cyan])"]
        return f'<supergraph_worktrees action="add" status="failed" detail="{escape((res.stdout + res.stderr).strip())}"/>\n', [f"[red]Worktree add failed:[/red] {(res.stdout + res.stderr).strip()}"]

    res = subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=resolved, capture_output=True, text=True)
    ok = res.returncode == 0
    return f'<supergraph_worktrees action="remove" status="{"removed" if ok else "failed"}" path="{escape(str(wt_dir))}"/>\n', [f"Worktree remove: [bold {'green' if ok else 'red'}]{'OK' if ok else 'FAILED'}[/bold {'green' if ok else 'red'}] ({wt_dir})"]
