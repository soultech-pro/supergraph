from __future__ import annotations

import pathlib

from supergraph.analyzers.events_adr import extract_adr_invariants, run_async_events_audit
from supergraph.analyzers.pipelines import load_pipelines
from supergraph.analyzers.what_if_weight import run_weight_budget, run_what_if
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph


def test_what_if_weight_events_adr_and_pipelines(tmp_path: pathlib.Path) -> None:
    (tmp_path / "docs/adr").mkdir(parents=True)
    (tmp_path / "src").mkdir(parents=True)

    (tmp_path / "docs/adr/ADR-014-cache.md").write_text("# ADR-014 Use Redis\nStatus: Accepted\n", encoding="utf-8")
    (tmp_path / "src/pub.py").write_text(
        "# @adr(ADR-014)\ndef trigger(bus):\n    bus.publish('order.created', {})\n",
        encoding="utf-8",
    )
    (tmp_path / "src/sub.py").write_text(
        "from src.pub import trigger\n@bus.consumer('order.created')\ndef handle():\n    return trigger\n",
        encoding="utf-8",
    )

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    wi_xml, _ = run_what_if(sg, "cut", "src/sub.py", "src/pub.py")
    assert 'edges_before="1" edges_after="0"' in wi_xml

    wt_xml, _ = run_weight_budget(sg, target="src/sub.py")
    assert 'transitive_modules="2"' in wt_xml

    ev_xml, _ = run_async_events_audit(sg)
    assert 'name="order.created" status="LINKED"' in ev_xml

    adrs = extract_adr_invariants(sg, ["src/pub.py"])
    assert adrs and adrs[0][0] == "ADR-014" and "Use Redis" in adrs[0][1]
    assert "quick" in load_pipelines(tmp_path) and "release" in load_pipelines(tmp_path)
