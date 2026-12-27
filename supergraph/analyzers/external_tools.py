from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from supergraph.analyzers.tool_orchestrator import resolve_tool_bin
from supergraph.config import SupergraphConfig
from supergraph.parsers.py_parser import PyFileInfo

SG_BIN_DIR = pathlib.Path(sys.executable).parent
_VULTURE_LINE_RE = re.compile(r"^([^:]+):(\d+):")


@dataclass
class ToolCheckResult:
    tool: str
    exit_code: int
    output: str


def _is_in_protocol(rel_file: str, lineno: int, py_files: dict[str, PyFileInfo]) -> bool:
    pf = py_files.get(rel_file)
    return any(start <= lineno <= end for start, end in pf.protocol_line_ranges) if pf else False


def _run_ruff_check(cfg: SupergraphConfig, py_targets: list[str]) -> ToolCheckResult | None:
    ruff_bin = SG_BIN_DIR / "ruff"
    if not (ruff_bin.is_file() and py_targets):
        return None
    res = subprocess.run([str(ruff_bin), "check", "--select", "E9,F63,F7,F82", "--output-format", "concise", *py_targets], cwd=cfg.root, capture_output=True, text=True)
    return ToolCheckResult("ruff_fatal_and_name_errors", res.returncode, (res.stdout + res.stderr).strip())


def _filter_vulture_line(line: str, cfg: SupergraphConfig, py_files: dict[str, PyFileInfo]) -> bool:
    if not line.strip():
        return False
    m = _VULTURE_LINE_RE.match(line)
    if not m:
        return True
    try:
        rel_f = str(pathlib.Path(m.group(1)).resolve().relative_to(cfg.root)).replace("\\", "/")
    except Exception:
        rel_f = m.group(1).replace("\\", "/")
    return not _is_in_protocol(rel_f, int(m.group(2)), py_files)


def _run_vulture_check(cfg: SupergraphConfig, py_files: dict[str, PyFileInfo], scope_files: list[str] | None, py_targets: list[str]) -> ToolCheckResult | None:
    vulture_bin = SG_BIN_DIR / "vulture"
    if not vulture_bin.is_file():
        return None
    v_targets = py_targets if scope_files is not None else [str(d) for d in (cfg.root / "apps/backend/src", cfg.root / "src", cfg.root / "supergraph") if d.is_dir()]
    if not v_targets:
        return None
    res = subprocess.run([str(vulture_bin), *v_targets, "--min-confidence", "90"], cwd=cfg.root, capture_output=True, text=True)
    kept = [ln for ln in (res.stdout + res.stderr).splitlines() if _filter_vulture_line(ln, cfg, py_files)]
    return ToolCheckResult("vulture_dead_code_90", 3 if kept else 0, "\n".join(kept))


def _run_tsc_or_govet(cfg: SupergraphConfig) -> list[ToolCheckResult]:
    out: list[ToolCheckResult] = []
    for ts_dir in (cfg.root / "apps/web", cfg.root):
        tsc_bin = ts_dir / "node_modules/.bin/tsc"
        if (ts_dir / "tsconfig.json").is_file() and tsc_bin.is_file():
            res = subprocess.run([str(tsc_bin), "--noEmit"], cwd=ts_dir, capture_output=True, text=True)
            out.append(ToolCheckResult(f"tsc ({ts_dir.relative_to(cfg.root)})", res.returncode, (res.stdout + res.stderr).strip()))
            break
    if (cfg.root / "go.mod").is_file():
        gci = shutil.which("golangci-lint") or str(pathlib.Path.home() / "go/bin/golangci-lint")
        if pathlib.Path(gci).is_file():
            res = subprocess.run([gci, "run", "--fast", "./..."], cwd=cfg.root, capture_output=True, text=True)
            out.append(ToolCheckResult("golangci_lint_fast", res.returncode, (res.stdout + res.stderr).strip()))
        elif shutil.which("go"):
            res = subprocess.run(["go", "vet", "./..."], cwd=cfg.root, capture_output=True, text=True)
            out.append(ToolCheckResult("go_vet", res.returncode, (res.stdout + res.stderr).strip()))
    return out


def _run_oxlint_or_biome(cfg: SupergraphConfig) -> ToolCheckResult | None:
    if not ((cfg.root / "package.json").is_file() or (cfg.root / "apps/web/package.json").is_file()):
        return None
    for tool, args in (("oxlint", ["--quiet"]), ("biome", ["lint"])):
        bin_p = resolve_tool_bin(tool)
        if bin_p:
            res = subprocess.run([bin_p, *args, "."], cwd=cfg.root, capture_output=True, text=True)
            return ToolCheckResult(tool, res.returncode, (res.stdout + res.stderr).strip())
    return None


def run_external_checks(cfg: SupergraphConfig, py_files: dict[str, PyFileInfo], scope_files: list[str] | None = None) -> list[ToolCheckResult]:
    py_targets = [str(cfg.root / f) for f in scope_files if f.endswith(".py") and (cfg.root / f).is_file()] if scope_files is not None else [str(cfg.root)]
    checks = [
        _run_ruff_check(cfg, py_targets) if (scope_files is None or py_targets) else None,
        _run_vulture_check(cfg, py_files, scope_files, py_targets) if (scope_files is None or py_targets) else None,
        _run_oxlint_or_biome(cfg),
        *_run_tsc_or_govet(cfg),
    ]
    return [c for c in checks if c is not None]
