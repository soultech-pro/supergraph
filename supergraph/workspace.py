from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any
from rich.console import Console
from rich.panel import Panel

WORKSPACE_DIRNAME = ".supergraph"
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_.-]+")

_CMD_SUBDIR: dict[str, str] = {
    "pack": "context", "ctx": "context", "slice": "context", "handoff": "context",
    "spec": "context", "fix_pack": "context", "repair": "context", "blueprint": "context",
    "task_split": "context", "delta": "context",
    "diagram": "diagrams", "flow": "diagrams",
    "review": "diffs", "stack": "diffs", "split": "diffs", "codemod": "diffs",
    "recipe": "diffs", "scaffold": "diffs",
    "harvest": "harvest",
}
_DIAGRAM_EXTS = frozenset({"mmd", "d2", "svg"})


@dataclass
class _RuntimeUIState:
    compact: bool = False
    json_out: bool = False
    start_ts: float = 0.0
    cache_mode: str = "disk-cache"


_UI_STATE = _RuntimeUIState()


def configure_runtime_ui(compact: bool = False, json_out: bool = False) -> None:
    _UI_STATE.compact = compact
    _UI_STATE.json_out = json_out
    _UI_STATE.start_ts = time.perf_counter()
    _UI_STATE.cache_mode = "disk-cache"


def _elapsed_ms() -> float:
    if _UI_STATE.start_ts <= 0.0:
        return 0.0
    return round((time.perf_counter() - _UI_STATE.start_ts) * 1000.0, 1)


@dataclass
class OutputSpec:
    cmd_name: str
    slug_label: str
    explicit_out: pathlib.Path | None = None
    clip: bool = False
    raw_stdout: bool = False
    summary_lines: list[str] | None = None
    ext: str = "xml"
    next_step: str | None = None


@dataclass
class ArtifactReceipt:
    saved_path: pathlib.Path
    latest_path: pathlib.Path
    bytes_size: int
    approx_tokens: int
    copied_to_clipboard: bool


def ensure_project_workspace(project_root: pathlib.Path) -> pathlib.Path:
    ws = project_root.resolve() / WORKSPACE_DIRNAME
    ws.mkdir(parents=True, exist_ok=True)
    gi = ws / ".gitignore"
    if not gi.is_file():
        gi.write_text("*\n", encoding="utf-8")
    return ws


def artifact_subdir_for(cmd_name: str, ext: str = "xml") -> str:
    if ext in _DIAGRAM_EXTS:
        return "diagrams"
    return _CMD_SUBDIR.get(cmd_name, "reports")


def make_slug(label: str) -> str:
    cleaned = _SLUG_RE.sub("_", label.strip().lower()).strip("_.")
    return cleaned[:48] or "all"


def copy_to_os_clipboard(text: str) -> bool:
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text, text=True, check=True, timeout=3)
                return True
            except Exception:
                continue
    return False


def git_dirty_nodes(sg: Any) -> list[str]:
    res = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=sg.cfg.root, capture_output=True, text=True)
    out = [ln[3:].strip().split(" -> ")[-1].strip() for ln in res.stdout.splitlines() if len(ln) > 3]
    return sorted({c for c in out if c in sg.digraph})


def resolve_targets_with_fns(sg: Any, targets: list[str]) -> tuple[list[str], dict[str, str]]:
    seeds: list[str] = []
    surgical_fns: dict[str, str] = {}
    for raw in targets:
        if ":" in raw and not pathlib.Path(raw).drive:
            file_part, fn_part = raw.split(":", 1)
            for m in sg.resolve_query_targets(file_part):
                seeds.append(m)
                surgical_fns[m] = fn_part
        else:
            seeds.extend(sg.resolve_query_targets(raw))
    return sorted(set(seeds)), surgical_fns


def _resolve_target_path(ws: pathlib.Path, spec: OutputSpec) -> pathlib.Path:
    if spec.explicit_out is not None:
        return spec.explicit_out.resolve()
    sub = ws / artifact_subdir_for(spec.cmd_name, spec.ext)
    sub.mkdir(parents=True, exist_ok=True)
    return sub / f"{spec.cmd_name}_{make_slug(spec.slug_label)}.{spec.ext}"


def _print_json_receipt(spec: OutputSpec, rel_saved: pathlib.Path, receipt: ArtifactReceipt) -> None:
    payload = {
        "cmd": spec.cmd_name,
        "slug": spec.slug_label,
        "artifact": str(rel_saved),
        "bytes": receipt.bytes_size,
        "approx_tokens": receipt.approx_tokens,
        "elapsed_ms": _elapsed_ms(),
        "copied": receipt.copied_to_clipboard,
        "next_step": spec.next_step,
    }
    print(json.dumps(payload, ensure_ascii=False))


def _print_tty_panel(spec: OutputSpec, rel_saved: pathlib.Path, receipt: ArtifactReceipt) -> None:
    ms = _elapsed_ms()
    tel = f"{ms:.0f}ms · {_UI_STATE.cache_mode}" if ms > 0 else _UI_STATE.cache_mode
    if _UI_STATE.compact:
        nxt = f" | Next: {spec.next_step}" if spec.next_step else ""
        print(f"[sg {spec.cmd_name}] {rel_saved} ({receipt.bytes_size / 1024:.1f} KB · ~{receipt.approx_tokens:,} tok · {tel}){nxt}")
        return
    body = list(spec.summary_lines or [])
    clip_tag = " · [bold cyan]Copied![/bold cyan]" if receipt.copied_to_clipboard else " · [dim](-c to copy)[/dim]"
    body.append(f"[green]Artifact:[/green] [bold white]{rel_saved}[/bold white] [dim]({receipt.bytes_size / 1024:.1f} KB · ~{receipt.approx_tokens:,} tok · {tel})[/dim]{clip_tag}")
    if spec.next_step:
        body.append(f"[bold gold1]Next:[/bold gold1] [cyan]{spec.next_step}[/cyan]")
    Console().print(Panel("\n".join(body), title=f"[bold gold1]supergraph {spec.cmd_name}[/bold gold1] · [cyan]{spec.slug_label}[/cyan]", border_style="gold1"))


def persist_and_present(project_root: pathlib.Path, spec: OutputSpec, content: str) -> ArtifactReceipt:
    ws = ensure_project_workspace(project_root)
    auto_path = _resolve_target_path(ws, spec)
    auto_path.parent.mkdir(parents=True, exist_ok=True)
    auto_path.write_text(content, encoding="utf-8")

    latest_path = ws / f"latest.{spec.ext}"
    latest_path.write_text(content, encoding="utf-8")

    raw_bytes = len(content.encode("utf-8"))
    receipt = ArtifactReceipt(auto_path, latest_path, raw_bytes, max(1, raw_bytes // 4), copy_to_os_clipboard(content) if spec.clip else False)
    rel_saved = auto_path.relative_to(project_root.resolve()) if auto_path.is_relative_to(project_root.resolve()) else auto_path

    if _UI_STATE.json_out:
        _print_json_receipt(spec, rel_saved, receipt)
        return receipt

    is_tty = sys.stdout.isatty() and not spec.raw_stdout and spec.explicit_out is None
    if not is_tty:
        if spec.explicit_out is None and not spec.clip:
            print(content, end="")
        return receipt

    _print_tty_panel(spec, rel_saved, receipt)
    return receipt
