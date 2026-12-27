from __future__ import annotations

import math
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph


@dataclass(frozen=True)
class EvolutionItem:
    path: str
    commits: int
    max_cc: int
    age_days: int
    bus_factor: int
    author_entropy: float
    quadrant: str


def _max_cc_for_path(sg: RepoSupergraph, path: str) -> int:
    syms = sg.unit_symbols(path)
    vals = [getattr(s, "complexity", 1) for s in syms if not getattr(s, "is_protocol", False)]
    return max(vals) if vals else 1


def _shannon_entropy(counts: Counter[str]) -> float:
    total = sum(counts.values())
    if total <= 1 or len(counts) <= 1:
        return 0.0
    ent = -sum((c / total) * math.log2(c / total) for c in counts.values() if c > 0)
    return round(ent, 2)


def _classify_quadrant(commits: int, max_cc: int, age_days: int) -> str:
    if max_cc >= 10 and commits >= 5:
        return "BURNING_HOTSPOT"
    if max_cc >= 10 and commits <= 2 and age_days >= 60:
        return "STABLE_COMPLEX_CORE"
    if commits >= 8:
        return "HIGH_CHURN"
    return "HEALTHY"


def _parse_evolution_log(stdout: str, sg: RepoSupergraph) -> tuple[Counter[str], dict[str, Counter[str]], dict[str, int]]:
    commits: Counter[str] = Counter()
    authors: dict[str, Counter[str]] = {}
    oldest_ts: dict[str, int] = {}
    cur_author, cur_ts = "", 0

    for raw in stdout.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("---C|"):
            parts = ln.split("|")
            cur_author = parts[1] if len(parts) > 1 else "unknown"
            cur_ts = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            continue
        if ln in sg.digraph and "test" not in ln.lower():
            commits[ln] += 1
            authors.setdefault(ln, Counter())[cur_author] += 1
            if cur_ts > 0:
                oldest_ts[ln] = min(oldest_ts.get(ln, cur_ts), cur_ts)
    return commits, authors, oldest_ts


def analyze_code_evolution(sg: RepoSupergraph, days: int = 180) -> list[EvolutionItem]:
    """Adam Thornhill Forensics: Age x Churn x Complexity quadrant + Bus Factor author entropy."""
    res = subprocess.run(
        ["git", "log", f"--since={days}.days", "--name-only", "--pretty=format:---C|%ae|%at"],
        cwd=sg.cfg.root, capture_output=True, text=True,
    )
    if res.returncode != 0:
        return []
    commits, authors, oldest_ts = _parse_evolution_log(res.stdout, sg)
    now_ts = int(time.time())
    items: list[EvolutionItem] = []
    for p, cnt in commits.most_common(25):
        age_d = max(1, (now_ts - oldest_ts.get(p, now_ts)) // 86400)
        cc = _max_cc_for_path(sg, p)
        a_cnt = authors.get(p, Counter())
        items.append(EvolutionItem(p, cnt, cc, age_d, len(a_cnt), _shannon_entropy(a_cnt), _classify_quadrant(cnt, cc, age_d)))
    return items


def emit_evolution_xml(items: list[EvolutionItem]) -> str:
    out = [f'  <evolution_forensics count="{len(items)}">']
    for it in items:
        out.append(
            f'    <file_evolution path="{escape(it.path)}" commits="{it.commits}" max_cc="{it.max_cc}" '
            f'age_days="{it.age_days}" bus_factor="{it.bus_factor}" author_entropy="{it.author_entropy}" quadrant="{it.quadrant}"/>'
        )
    out.append("  </evolution_forensics>")
    return "\n".join(out)
