from __future__ import annotations

import pathlib
import shlex
import subprocess
import sys
import tomllib
from xml.sax.saxutils import escape

DEFAULT_PIPELINES: dict[str, list[str]] = {
    "quick": ["check", "bricks", "mri"],
    "release": ["check", "sec --strict", "boundaries --strict", "infra --strict", "preflight --strict"],
}


def load_pipelines(root: pathlib.Path) -> dict[str, list[str]]:
    pipes = dict(DEFAULT_PIPELINES)
    tp = root / ".supergraph.toml"
    if tp.is_file():
        raw = tomllib.loads(tp.read_text(encoding="utf-8")).get("pipelines", {})
        for k, steps in raw.items():
            if isinstance(steps, list):
                pipes[str(k)] = [str(s) for s in steps]
    return pipes


def run_declarative_pipeline(root: pathlib.Path, name: str) -> tuple[str, list[str], bool]:
    """Execute a named command pipeline from .supergraph.toml (or built-in quick/release)."""
    pipes = load_pipelines(root)
    if name not in pipes:
        avail = ", ".join(sorted(pipes))
        return f'<supergraph_pipeline name="{escape(name)}" error="Unknown pipeline" available="{escape(avail)}"/>\n', [f"[red]Unknown pipeline '{name}'[/red] (available: {avail})"], False

    sg_bin = str(pathlib.Path(sys.executable).parent / "supergraph")
    steps = pipes[name]
    results: list[tuple[str, int]] = []
    all_ok = True
    for step in steps:
        cmd = [sg_bin, "--compact", *shlex.split(step), "--root", str(root)]
        rc = subprocess.run(cmd, cwd=root, capture_output=True, text=True).returncode
        results.append((step, rc))
        if rc != 0:
            all_ok = False
            break

    out = [f'<supergraph_pipeline name="{escape(name)}" passed="{str(all_ok).lower()}" steps_run="{len(results)}" total_steps="{len(steps)}">']
    for step, rc in results:
        out.append(f'  <step command="{escape(step)}" exit_code="{rc}" status="{"OK" if rc == 0 else "FAILED"}"/>')
    out.append("</supergraph_pipeline>\n")
    col = "green" if all_ok else "red"
    return "\n".join(out), [f"Pipeline [bold cyan]{name}[/bold cyan]: [bold {col}]{'PASSED' if all_ok else 'FAILED'}[/bold {col}] ({len(results)}/{len(steps)} steps)"], all_ok
