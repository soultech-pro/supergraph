from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any
from supergraph.analyzers.clean_code import AuditFinding
from supergraph.graph.builder import pure_python_pagerank

BASELINE_FILENAME = ".supergraph-baseline.json"
_NORM_DIGITS_RE = re.compile(r"\b\d+\b")


def finding_fingerprint(f: AuditFinding) -> str:
    """Stable line-independent signature so shifting line numbers do not break the baseline."""
    stable_msg = _NORM_DIGITS_RE.sub("N", f.message)
    raw = f"{f.rule}|{f.file}|{stable_msg}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _max_node_cc(sg: Any, p: str) -> int:
    syms = sg.ts_files[p].symbols if p in sg.ts_files else (sg.py_files[p].symbols if p in sg.py_files else (sg.go_files[p].symbols if p in sg.go_files else []))
    vals = [getattr(s, "complexity", 1) for s in syms if not getattr(s, "is_protocol", False)]
    return max(vals) if vals else 1


def capture_topology_metrics(sg: Any) -> dict:
    top = sorted(pure_python_pagerank(sg.digraph).items(), key=lambda x: x[1], reverse=True)[:20]
    hubs = {}
    for p, _ in top:
        ca, ce, inst = sg.martin_metrics(p)
        props_cnt = sum(len(i.fields) for i in sg.ts_files[p].props_interfaces) if p in sg.ts_files else 0
        hubs[p] = {"ca": ca, "ce": ce, "instability": inst, "lines": sg.digraph.nodes[p].get("lines", 0), "max_cc": _max_node_cc(sg, p), "props": props_cnt}
    return {"nodes": sg.digraph.number_of_nodes(), "edges": sg.digraph.number_of_edges(), "cycles": len(sg.find_cycles()), "hubs": hubs}


def save_baseline(repo_root: pathlib.Path, findings: list[AuditFinding], sg: Any | None = None) -> pathlib.Path:
    counts: dict[str, int] = {}
    for f in findings:
        fp = finding_fingerprint(f)
        counts[fp] = counts.get(fp, 0) + 1
    payload = {
        "schema": "1.4.0",
        "total_recorded": len(findings),
        "fingerprints": dict(sorted(counts.items())),
        "topology": capture_topology_metrics(sg) if sg is not None else {},
    }
    dest = repo_root / BASELINE_FILENAME
    dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest


def filter_new_regressions(repo_root: pathlib.Path, findings: list[AuditFinding]) -> tuple[list[AuditFinding], bool]:
    """Return (only_new_findings_above_baseline, baseline_found)."""
    src = repo_root / BASELINE_FILENAME
    if not src.is_file():
        return findings, False
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
        budget: dict[str, int] = dict(raw.get("fingerprints", {}))
    except Exception:
        return findings, False

    regressions: list[AuditFinding] = []
    for f in findings:
        fp = finding_fingerprint(f)
        rem = budget.get(fp, 0)
        if rem > 0:
            budget[fp] = rem - 1
        else:
            regressions.append(f)
    return regressions, True
