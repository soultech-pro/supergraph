from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph

SG_BIN_DIR = pathlib.Path(sys.executable).parent

TOOL_REGISTRY: dict[str, tuple[str, str, str]] = {
    "oxlint": ("Rust", "Ultra-fast TS/JS/React linter", "npm i -g oxlint"),
    "biome": ("Rust", "TS/JS formatter & linter", "npm i -g @biomejs/biome"),
    "difft": ("Rust", "Structural AST diff (difftastic)", "cargo install difftastic"),
    "gitleaks": ("Go", "Entropy & Git-history secret scanner", "go install github.com/gitleaks/gitleaks/v8@latest"),
    "osv-scanner": ("Go", "Google CVE vulnerability scanner", "go install github.com/google/osv-scanner/cmd/osv-scanner@latest"),
    "deadcode": ("Go", "RTA compiler-grade Go dead-code detector", "go install golang.org/x/tools/cmd/deadcode@latest"),
    "d2": ("Go", "Declarative architecture diagram renderer", "go install oss.terrastruct.com/d2@latest"),
    "scc": ("Go", "LOC, complexity & COCOMO estimator", "go install github.com/boyter/scc/v3@latest"),
    "gh": ("Go", "GitHub CLI for Brick Harvester", "sudo apt install gh"),
    "ast-grep": ("Rust", "Structural AST codemod engine", "uv pip install ast-grep-cli"),
}


def resolve_tool_bin(name: str) -> str | None:
    hit = shutil.which(name)
    if hit:
        return hit
    home = pathlib.Path.home()
    for cand in (SG_BIN_DIR / name, home / "go/bin" / name, home / ".cargo/bin" / name, home / ".local/bin" / name):
        if cand.is_file():
            return str(cand)
    return None


def run_doctor_check() -> tuple[str, list[str]]:
    """Inspect installed Go/Rust ecosystem binaries and print install commands for missing ones."""
    found_cnt = 0
    out = [f'<supergraph_doctor tools="{len(TOOL_REGISTRY)}">']
    missing_hints: list[str] = []
    for name, (lang, role, install_cmd) in sorted(TOOL_REGISTRY.items()):
        bin_p = resolve_tool_bin(name)
        status = "installed" if bin_p else "missing"
        if bin_p:
            found_cnt += 1
        else:
            missing_hints.append(f"{name}: {install_cmd}")
        out.append(f'  <tool name="{name}" lang="{lang}" status="{status}" path="{escape(bin_p or "")}" purpose="{escape(role)}" install="{escape(install_cmd)}"/>')
    out.append("</supergraph_doctor>\n")
    summary = [f"Go/Rust Toolchain: [bold cyan]{found_cnt}/{len(TOOL_REGISTRY)}[/bold cyan] installed"]
    if missing_hints:
        summary.append(f"Install sample: [dim]{' | '.join(missing_hints[:3])}[/dim]")
    return "\n".join(out), summary


def collect_repo_imported_packages(sg: RepoSupergraph) -> set[str]:
    pkgs: set[str] = set()
    for pf in sg.py_files.values():
        pkgs.update(imp.lstrip(".").split(".")[0].lower() for imp in pf.imports_raw if imp)
    for tf in sg.ts_files.values():
        for imp in tf.imports_raw:
            if not imp.startswith((".", "@/")):
                parts = imp.split("/")
                pkgs.add(("/".join(parts[:2]) if imp.startswith("@") else parts[0]).lower())
    for gf in sg.go_files.values():
        pkgs.update(imp.lower() for imp in gf.imports_raw)
    return pkgs


def parse_osv_reachable(raw_json: str, imported_pkgs: set[str]) -> list[tuple[str, str, bool]]:
    try:
        data = json.loads(raw_json)
    except ValueError:
        return []
    hits: list[tuple[str, str, bool]] = []
    for res in data.get("results", []):
        for pkg_entry in res.get("packages", []):
            pkg_name = str(pkg_entry.get("package", {}).get("name", "")).lower()
            norm = pkg_name.replace("-", "_")
            reachable = (pkg_name in imported_pkgs) or (norm in imported_pkgs)
            for vuln in pkg_entry.get("vulnerabilities", []):
                vid = str(vuln.get("id", "CVE-UNKNOWN"))
                hits.append((pkg_name, vid, reachable))
    return hits


def scan_reachable_cves(sg: RepoSupergraph) -> list[tuple[str, str, bool]]:
    bin_p = resolve_tool_bin("osv-scanner")
    if not bin_p:
        return []
    res = subprocess.run([bin_p, "--format", "json", "-r", "."], cwd=sg.cfg.root, capture_output=True, text=True)
    if not res.stdout.strip():
        return []
    return parse_osv_reachable(res.stdout, collect_repo_imported_packages(sg))


def parse_gitleaks_json(raw_json: str) -> list[tuple[str, int, str]]:
    try:
        items = json.loads(raw_json)
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    return [(str(it.get("File", "")), int(it.get("StartLine", 1)), str(it.get("RuleID", "secret"))) for it in items[:40]]


def scan_gitleaks(root: pathlib.Path) -> list[tuple[str, int, str]]:
    bin_p = resolve_tool_bin("gitleaks")
    if not bin_p:
        return []
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        rep_path = pathlib.Path(tf.name)
    try:
        subprocess.run([bin_p, "detect", "--no-git", "--report-format", "json", "--report-path", str(rep_path)], cwd=root, capture_output=True, text=True)
        raw = rep_path.read_text(encoding="utf-8", errors="ignore") if rep_path.is_file() else ""
        return parse_gitleaks_json(raw)
    finally:
        rep_path.unlink(missing_ok=True)


def run_go_deadcode(root: pathlib.Path) -> list[str]:
    bin_p = resolve_tool_bin("deadcode")
    if not bin_p or not (root / "go.mod").is_file():
        return []
    res = subprocess.run([bin_p, "-json", "./..."], cwd=root, capture_output=True, text=True)
    try:
        pkgs = json.loads(res.stdout) if res.stdout.strip() else []
    except ValueError:
        return []
    out: list[str] = []
    for pkg in pkgs:
        for fn in pkg.get("Funcs", []):
            pos = fn.get("Position", {})
            out.append(f"{pos.get('Filename', '')}:{pos.get('Line', 1)} ({fn.get('Name', '')})")
    return out[:25]


def emit_d2_diagram(title: str, edges: list[tuple[str, str, str]]) -> str:
    """Emit clean declarative D2 diagram text from (src, dst, label) edges."""
    lines = [f"# {title}", "direction: right", ""]
    seen_edges: set[tuple[str, str, str]] = set()
    for src, dst, lbl in edges[:45]:
        key = (src, dst, lbl)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        s_id = src.replace("/", "_").replace(".", "_").replace(":", "_").replace("-", "_")
        d_id = dst.replace("/", "_").replace(".", "_").replace(":", "_").replace("-", "_")
        lines.append(f'{s_id}: "{src}"')
        lines.append(f'{d_id}: "{dst}"')
        arrow = f'{s_id} -> {d_id}: "{lbl}"' if lbl else f"{s_id} -> {d_id}"
        lines.append(arrow)
    return "\n".join(lines) + "\n"


def try_render_d2_svg(d2_path: pathlib.Path) -> pathlib.Path | None:
    bin_p = resolve_tool_bin("d2")
    if not bin_p:
        return None
    svg_path = d2_path.with_suffix(".svg")
    res = subprocess.run([bin_p, str(d2_path), str(svg_path)], capture_output=True, text=True)
    return svg_path if (res.returncode == 0 and svg_path.is_file()) else None


def render_structural_file_diff(old_path: pathlib.Path, new_text: str) -> bool:
    """Render structural AST diff via difftastic (difft) if installed; return True if rendered."""
    difft = resolve_tool_bin("difft")
    if not (difft and sys.stdout.isatty()):
        return False
    with tempfile.NamedTemporaryFile(suffix=old_path.suffix, mode="w", encoding="utf-8", delete=False) as tf:
        tf.write(new_text)
        tmp_p = pathlib.Path(tf.name)
    try:
        subprocess.run([difft, "--color=always", str(old_path), str(tmp_p)], check=False)
        return True
    finally:
        tmp_p.unlink(missing_ok=True)


def _run_install_cmd(install_cmd: str) -> tuple[bool, str]:
    parts = install_cmd.split()
    if not parts or not shutil.which(parts[0]):
        return False, f"installer '{parts[0] if parts else ''}' not in PATH"
    res = subprocess.run(parts, capture_output=True, text=True)
    return res.returncode == 0, (res.stderr or res.stdout).strip()[:160]


def install_missing_tools() -> tuple[str, list[str]]:
    """Auto-install missing Go/Rust/Node ecosystem binaries using available package managers."""
    installed, skipped, failed = 0, 0, 0
    out = ['<supergraph_doctor_install>']
    for name, (lang, _, install_cmd) in sorted(TOOL_REGISTRY.items()):
        if resolve_tool_bin(name):
            out.append(f'  <tool name="{name}" lang="{lang}" status="already_installed"/>')
            continue
        if install_cmd.startswith("sudo "):
            skipped += 1
            out.append(f'  <tool name="{name}" lang="{lang}" status="manual_required" cmd="{escape(install_cmd)}"/>')
            continue
        ok, msg = _run_install_cmd(install_cmd)
        if ok:
            installed += 1
            out.append(f'  <tool name="{name}" lang="{lang}" status="installed"/>')
        else:
            failed += 1
            out.append(f'  <tool name="{name}" lang="{lang}" status="failed" detail="{escape(msg)}"/>')
    out.append("</supergraph_doctor_install>\n")
    summary = [f"Auto-Install: [bold green]+{installed} installed[/bold green] · [yellow]{skipped} manual[/yellow] · [red]{failed} failed[/red]"]
    return "\n".join(out), summary
