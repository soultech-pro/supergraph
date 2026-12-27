from __future__ import annotations

import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph

ASYNC_SCREEN_ROLES = frozenset({"FE_05_Screen", "FE_04_Template", "FE_03_Organism"})
LOADING_TOKENS = ("isLoading", "loading", "isPending", "Skeleton", "Spinner", "Loader", "Suspense")
ERROR_TOKENS = ("isError", "error", "ErrorState", "Alert", "toast", "onError", "catch", "retry")
EMPTY_TOKENS = (".length", "Empty", "isEmpty", "noData", "fallback")
INTERACTIVE_TAG_RE = re.compile(r"<(?:Button|Input|Select|Textarea|Switch|Checkbox|Modal|Dialog|Drawer|Tabs)\b")
NON_INTERACTIVE_CLICK_RE = re.compile(r"<(?:div|span)\b(?![^>]*\b(?:role|tabIndex)=)[^>]*\bonClick=")
IMG_NO_ALT_RE = re.compile(r"<img\b(?![^>]*\balt=)[^>]*>")
ICON_BTN_NO_LABEL_RE = re.compile(r"<button\b(?![^>]*\b(?:aria-label|title)=)[^>]*>\s*<[A-Z][A-Za-z0-9_]*[^>]*/?>\s*</button>")


@dataclass(frozen=True)
class UxFinding:
    severity: str
    rule: str
    file: str
    line: int
    detail: str


def _is_async_component(sg: RepoSupergraph, tf, src: str) -> bool:
    if tf.http_calls or any(tok in src for tok in ("useQuery(", "useMutation(", "fetch(")):
        return True
    for dep in tf.resolved_deps:
        if sg.cfg.is_api_barrel_path(dep) or sg.digraph.nodes.get(dep, {}).get("role") in ("FE_SDK", "FE_Store"):
            return True
    return False


def _check_async_state_triad(p: str, src: str) -> list[UxFinding]:
    out: list[UxFinding] = []
    if not any(tok in src for tok in LOADING_TOKENS):
        out.append(UxFinding("warn", "UX_MISSING_LOADING_STATE", p, 1, "Async screen/organism lacks visible loading/Skeleton feedback"))
    if not any(tok in src for tok in ERROR_TOKENS):
        out.append(UxFinding("warn", "UX_MISSING_ERROR_STATE", p, 1, "Async screen/organism lacks visible error state or retry handler"))
    if ".map(" in src and not any(tok in src for tok in EMPTY_TOKENS):
        out.append(UxFinding("info", "UX_MISSING_EMPTY_STATE", p, 1, "List rendering (.map) without explicit empty-state guard"))
    return out


def _check_wcag_patterns(p: str, src: str) -> list[UxFinding]:
    out: list[UxFinding] = []
    for idx, ln in enumerate(src.splitlines(), 1):
        if NON_INTERACTIVE_CLICK_RE.search(ln):
            out.append(UxFinding("warn", "A11Y_NON_INTERACTIVE_CLICK", p, idx, "Clickable <div>/<span> missing role & tabIndex for keyboard users"))
        if IMG_NO_ALT_RE.search(ln):
            out.append(UxFinding("warn", "A11Y_IMG_MISSING_ALT", p, idx, "<img> element missing 'alt' attribute"))
    for m in ICON_BTN_NO_LABEL_RE.finditer(src):
        ln_no = src[:m.start()].count("\n") + 1
        out.append(UxFinding("warn", "A11Y_ICON_BUTTON_NO_LABEL", p, ln_no, "Icon-only <button> missing aria-label or title"))
    return out


def _screen_cognitive_density(tf, src: str) -> int:
    controls = len(INTERACTIVE_TAG_RE.findall(src))
    cbs = sum(1 for iface in tf.props_interfaces for f in iface.fields if f.is_callback)
    states = sum(len(s.state_vars) for s in tf.symbols)
    return controls + cbs + states


def run_ux_audit(sg: RepoSupergraph) -> tuple[str, list[str], int]:
    """Deterministic UI/UX & WCAG 2.2 AA AST Inspector (Async State Triad, a11y, Cognitive Density)."""
    findings: list[UxFinding] = []
    ui_scanned = 0

    for p, tf in sorted(sg.ts_files.items()):
        if tf.role in ("FE_Test", "FE_SDK", "FE_Store"):
            continue
        ui_scanned += 1
        src = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")
        findings.extend(_check_wcag_patterns(p, src))
        if tf.role in ASYNC_SCREEN_ROLES and _is_async_component(sg, tf, src):
            findings.extend(_check_async_state_triad(p, src))
        if tf.role == "FE_05_Screen":
            density = _screen_cognitive_density(tf, src)
            if density > 22:
                findings.append(UxFinding("info", "UX_HIGH_COGNITIVE_DENSITY", p, 1, f"Screen cognitive density={density} (controls+callbacks+state > 22); split into progressive sub-organisms"))

    out = [f'<supergraph_ux_audit ui_files="{ui_scanned}" findings="{len(findings)}">']
    for f in findings:
        out.append(f'  <ux_finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}" line="{f.line}">{escape(f.detail)}</ux_finding>')
    out.append("</supergraph_ux_audit>\n")

    col = "yellow" if findings else "green"
    summary = [f"UI Files Scanned: [bold cyan]{ui_scanned}[/bold cyan] · UX & WCAG Findings: [bold {col}]{len(findings)}[/bold {col}]"]
    return "\n".join(out), summary, len(findings)
