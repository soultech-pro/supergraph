from __future__ import annotations

import pathlib
import re
from collections import defaultdict
from xml.sax.saxutils import escape

from supergraph.graph.builder import RepoSupergraph

_PRODUCER_RE = re.compile(r"""(?:\.publish|\.emit|\.send_task|\.produce)\(\s*['"]([a-zA-Z0-9_.:-]+)['"]""")
_CONSUMER_RE = re.compile(r"""(?:@[\w.]*(?:consumer|subscribe|on_event|task)|\.subscribe|\.on)\(\s*['"]([a-zA-Z0-9_.:-]+)['"]""")
_ADR_TAG_RE = re.compile(r"@adr\(\s*([A-Za-z0-9_-]+)\s*\)")


def _scan_file_events(root: pathlib.Path, rel_p: str, producers: dict[str, list[str]], consumers: dict[str, list[str]]) -> None:
    text = (root / rel_p).read_text(encoding="utf-8", errors="ignore")
    for m in _PRODUCER_RE.finditer(text):
        producers[m.group(1)].append(rel_p)
    for m in _CONSUMER_RE.finditer(text):
        consumers[m.group(1)].append(rel_p)


def _format_event_topic(topic: str, producers: dict[str, list[str]], consumers: dict[str, list[str]]) -> tuple[str, bool]:
    pr = sorted(set(producers.get(topic, [])))
    co = sorted(set(consumers.get(topic, [])))
    if pr and co:
        st, is_orphan = "LINKED", False
    else:
        st, is_orphan = ("NO_CONSUMER" if pr else "NO_PRODUCER"), True
    tag = f'  <event_topic name="{escape(topic)}" status="{st}" producers="{escape(",".join(pr))}" consumers="{escape(",".join(co))}"/>'
    return tag, is_orphan


def run_async_events_audit(sg: RepoSupergraph) -> tuple[str, list[str]]:
    """Async Event & Queue Linker: links publish/emit/send_task <-> consumer/subscribe/on across codebase."""
    producers: dict[str, list[str]] = defaultdict(list)
    consumers: dict[str, list[str]] = defaultdict(list)
    for p in sorted(sg.digraph.nodes()):
        if "test" not in p.lower() and (sg.cfg.root / p).is_file():
            _scan_file_events(sg.cfg.root, p, producers, consumers)

    topics = sorted(set(producers) | set(consumers))
    rows = [_format_event_topic(t, producers, consumers) for t in topics]
    orphans = sum(1 for _, is_orp in rows if is_orp)
    out = [f'<supergraph_events topics="{len(topics)}" orphan_topics="{orphans}">', *(r[0] for r in rows), "</supergraph_events>\n"]
    col = "yellow" if orphans else "green"
    return "\n".join(out), [f"Async Event Topics: [bold cyan]{len(topics)}[/bold cyan] · Orphan Topics: [bold {col}]{orphans}[/bold {col}]"]


def _read_adr_summary(root: pathlib.Path, adr_id: str) -> str:
    adr_dir = root / "docs/adr"
    if not adr_dir.is_dir():
        return f"Referenced {adr_id} (docs/adr not found)"
    for cand in sorted(adr_dir.glob(f"*{adr_id}*.md")):
        lines = [ln.strip() for ln in cand.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        return " | ".join(lines[:3])[:220]
    return f"Referenced {adr_id} (file not found in docs/adr)"


def extract_adr_invariants(sg: RepoSupergraph, paths: list[str]) -> list[tuple[str, str]]:
    """Scan @adr(ADR-XXX) tags in target files and resolve their summaries from docs/adr/."""
    found_ids: set[str] = set()
    for p in paths:
        fp = sg.cfg.root / p
        if fp.is_file():
            found_ids.update(_ADR_TAG_RE.findall(fp.read_text(encoding="utf-8", errors="ignore")))
    return [(aid, _read_adr_summary(sg.cfg.root, aid)) for aid in sorted(found_ids)]
