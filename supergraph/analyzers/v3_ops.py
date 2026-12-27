from __future__ import annotations
import pathlib
import re
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape
from supergraph.analyzers.ai_scaffolding import build_delta_xml, build_edit_order_xml, build_invariants_xml
from supergraph.analyzers.baseline import BASELINE_FILENAME, capture_topology_metrics, filter_new_regressions
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.external_tools import run_external_checks
from supergraph.analyzers.mission_pack import run_blast_verification
from supergraph.analyzers.sql_auditor import run_sql_and_migration_audit
from supergraph.emitters.xml_emitter import emit_findings_block
from supergraph.graph.builder import RepoSupergraph, pure_python_pagerank
from supergraph.workspace import git_dirty_nodes

SG_BIN_DIR = pathlib.Path(sys.executable).parent
PURE_ATOMIC_ROLES = frozenset({"FE_00_Quark", "FE_00_Skeleton", "FE_01_Atom", "FE_02_Molecule"})
FORBIDDEN_ATOMIC_DEPS = frozenset({"FE_Store", "FE_SDK"})
_HUNK_SYM_RE = re.compile(r"^@@[^@]+@@\s*(?:async\s+def|def|class|func|export\s+function|function)\s+([A-Za-z0-9_]+)")

def _extract_git_modified_symbols(root: pathlib.Path) -> list[str]:
    res = subprocess.run(["git", "diff", "-U0"], cwd=root, capture_output=True, text=True)
    cur_f, syms = "", []
    for ln in res.stdout.splitlines():
        if ln.startswith("+++ b/"):
            cur_f = ln[6:].strip()
        elif ln.startswith("@@"):
            m = _HUNK_SYM_RE.match(ln)
            if m and cur_f:
                syms.append(f"{cur_f}:{m.group(1)}")
    return sorted(set(syms))[:25]

def build_handoff_xml(sg: RepoSupergraph, note: str = "") -> tuple[str, list[str]]:
    """Build compact session-relay XML packet (4-10 KB) with git delta, modified symbols, verify status & invariants."""
    dirty = git_dirty_nodes(sg)
    mod_syms = _extract_git_modified_symbols(sg.cfg.root)
    delta_xml, _ = build_delta_xml(sg)
    depths, used_sdk = sg.slice_subgraph(dirty, forward_hops=1, reverse_hops=1) if dirty else ({}, set())
    scope = sorted(depths.keys()) if depths else None
    findings = run_clean_code_audit(sg, scope_paths=set(scope) if scope else None)
    regressions, has_base = filter_new_regressions(sg.cfg.root, findings)
    tools = run_external_checks(sg.cfg, sg.py_files, scope) if dirty else []
    failed_tools = [f"{t.tool}(exit={t.exit_code})" for t in tools if t.exit_code != 0]

    out = [f'<supergraph_handoff dirty_files="{len(dirty)}" modified_symbols="{len(mod_syms)}" new_regressions="{len(regressions)}" failed_linters="{len(failed_tools)}" baseline_active="{str(has_base).lower()}">']
    out.append("  <resume_protocol>Session Handoff Packet. Review mission_note, preserve invariants, fix clean_code_findings, and emit surgical &lt;&lt;&lt;FILE / &lt;&lt;&lt;SEARCH / === / &gt;&gt;&gt; blocks for supergraph apply.</resume_protocol>")
    if note:
        out.append(f"  <mission_note>{escape(note)}</mission_note>")
    if mod_syms:
        out.append(f'  <modified_symbols>{escape(", ".join(mod_syms))}</modified_symbols>')
    if failed_tools:
        out.append(f'  <failed_linters>{escape(", ".join(failed_tools))}</failed_linters>')
    out.append(f"  {delta_xml.strip()}")
    if depths:
        out.extend([build_invariants_xml(sg, depths, used_sdk), build_edit_order_xml(sg, dirty)])
    out.extend(emit_findings_block(regressions[:25], "  "))
    out.append(f'  <modified_skeletons count="{len(dirty)}">')
    for p in dirty[:15]:
        skel = sg.unit_skeleton(p).replace("]]>", "]]]]><![CDATA[>")
        out.append(f'    <file path="{escape(p)}" mode="skeleton"><![CDATA[\n{skel}\n]]></file>')
    out.extend(["  </modified_skeletons>", "</supergraph_handoff>\n"])
    return "\n".join(out), [f"Dirty Files: [bold cyan]{len(dirty)}[/bold cyan] · Modified Symbols: [bold]{len(mod_syms)}[/bold] · Active Regressions: [bold yellow]{len(regressions)}[/bold yellow]"]

def _autofix_python(root: pathlib.Path, py_t: list[str], dry: bool) -> list[str]:
    ruff = SG_BIN_DIR / "ruff"
    if not (ruff.is_file() and py_t):
        return []
    r1 = subprocess.run([str(ruff), "check", "--diff" if dry else "--fix", *py_t], cwd=root, capture_output=True, text=True)
    r2 = subprocess.run([str(ruff), "format", "--check" if dry else "--quiet", *py_t], cwd=root, capture_output=True, text=True)
    return [f"ruff_check_and_format({len(py_t)} py files, fix_rc={r1.returncode}, fmt_rc={r2.returncode})"]

def _autofix_go(root: pathlib.Path, go_t: list[str], dry: bool) -> list[str]:
    if not go_t:
        return []
    out: list[str] = []
    if shutil.which("gofmt"):
        res = subprocess.run(["gofmt", "-l" if dry else "-w", *go_t], cwd=root, capture_output=True, text=True)
        out.append(f"gofmt({len(go_t)} files, touched={len(res.stdout.splitlines())})")
    gci = shutil.which("golangci-lint") or str(pathlib.Path.home() / "go/bin/golangci-lint")
    if not dry and pathlib.Path(gci).is_file():
        subprocess.run([gci, "run", "--fix", "--fast", "./..."], cwd=root, capture_output=True, text=True)
        out.append("golangci_lint_fix(applied)")
    return out

def _autofix_sql_and_tokens(sg: RepoSupergraph, scope: set[str], dry: bool) -> list[str]:
    actions: list[str] = []
    for fk in run_sql_and_migration_audit(sg.cfg, [p for p in sorted(sg.py_files) if p in scope]).unindexed_fks:
        fp = sg.cfg.root / fk.file
        lines = fp.read_text(encoding="utf-8").splitlines()
        ln = lines[fk.line - 1] if 1 <= fk.line <= len(lines) else ""
        if "index=" not in ln and ln.rstrip().endswith(")"):
            pos = ln.rfind(")")
            lines[fk.line - 1] = f"{ln[:pos]}, index=True{ln[pos:]}"
            actions.append(f"sql_fk_index:{fk.file}:{fk.line}")
            if not dry:
                fp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if sg.cfg.hex_token_map:
        actions.extend(_replace_ts_hex_tokens(sg, scope, dry))
    actions.extend(_demote_dead_ts_exports(sg, scope, dry))
    return actions

def _replace_ts_hex_tokens(sg: RepoSupergraph, scope: set[str], dry: bool) -> list[str]:
    acts: list[str] = []
    for p in sorted(scope):
        if p not in sg.ts_files or not sg.ts_files[p].hardcoded_hex:
            continue
        fp = sg.cfg.root / p
        txt = fp.read_text(encoding="utf-8")
        new_txt = txt
        for hx, _ in sg.ts_files[p].hardcoded_hex:
            tok = sg.cfg.hex_token_map.get(hx.lower())
            if tok:
                new_txt = new_txt.replace(hx, tok)
        if new_txt != txt:
            acts.append(f"design_tokens:{p}")
            if not dry:
                fp.write_text(new_txt, encoding="utf-8")
    return acts

def _demote_dead_ts_exports(sg: RepoSupergraph, scope: set[str], dry: bool) -> list[str]:
    dead_by_file: dict[str, set[int]] = {}
    for p, _, ln in sg.find_dead_ts_exports():
        if p in scope:
            dead_by_file.setdefault(p, set()).add(ln)
    acts: list[str] = []
    for p, lns in dead_by_file.items():
        fp = sg.cfg.root / p
        lines = fp.read_text(encoding="utf-8").splitlines()
        changed = 0
        for ln_no in lns:
            if 1 <= ln_no <= len(lines) and lines[ln_no - 1].startswith("export "):
                lines[ln_no - 1] = lines[ln_no - 1].replace("export ", "", 1)
                changed += 1
        if changed:
            acts.append(f"demote_unused_export:{p}({changed})")
            if not dry:
                fp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return acts

def _backup_files(root: pathlib.Path, scope_files: list[str]) -> dict[str, bytes]:
    return {p: (root / p).read_bytes() for p in scope_files if (root / p).is_file()}

def _verify_or_rollback(sg: RepoSupergraph, scope_files: list[str], backups: dict[str, bytes]) -> bool:
    _, _, verify_ok = run_blast_verification(sg, scope_files[:12], "autofix_guard", ratchet=True)
    if verify_ok:
        return False
    for p, raw_b in backups.items():
        (sg.cfg.root / p).write_bytes(raw_b)
    return True

def _autofix_badge(rolled_back: bool, dry_run: bool) -> str:
    if rolled_back:
        return "[bold red]ROLLED BACK[/bold red]"
    return "[bold cyan]DRY-RUN[/bold cyan]" if dry_run else "[bold green]APPLIED & VERIFIED[/bold green]"

def run_autofix(sg: RepoSupergraph, scope_files: list[str], dry_run: bool = False) -> tuple[str, list[str]]:
    """Deterministic fixer with SpaceX-style protective verification & automatic rollback on regression."""
    backups = _backup_files(sg.cfg.root, scope_files)
    py_t = [p for p in scope_files if p.endswith(".py") and p in backups]
    go_t = [p for p in scope_files if p.endswith(".go") and p in backups]

    actions = _autofix_python(sg.cfg.root, py_t, dry_run)
    actions.extend(_autofix_go(sg.cfg.root, go_t, dry_run))
    actions.extend(_autofix_sql_and_tokens(sg, set(scope_files), dry_run))

    rolled_back = _verify_or_rollback(sg, scope_files, backups) if (not dry_run and scope_files) else False
    if rolled_back:
        actions.append("PROTECTIVE_ROLLBACK: verification failed, restored original files")

    out = [f'<supergraph_autofix dry_run="{str(dry_run).lower()}" rolled_back="{str(rolled_back).lower()}" scope_files="{len(scope_files)}" actions="{len(actions)}">']
    out.extend(f"  <action>{escape(a)}</action>" for a in actions)
    out.append("</supergraph_autofix>\n")
    return "\n".join(out), [f"Status: {_autofix_badge(rolled_back, dry_run)} · Scope: [bold]{len(scope_files)}[/bold] files · Actions: [bold]{len(actions)}[/bold]"]

from supergraph.analyzers.v3_ops_preflight_xml import run_arch_drift as run_arch_drift, build_preflight_xml as build_preflight_xml
