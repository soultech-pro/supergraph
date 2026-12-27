from __future__ import annotations

import json
import pathlib

from supergraph.emitters.rich_ui import format_instability_bar, render_progress_bar
from supergraph.workspace import OutputSpec, configure_runtime_ui, persist_and_present


def test_workspace_structured_routing_and_json_mode(tmp_path: pathlib.Path, capsys) -> None:
    configure_runtime_ui(compact=False, json_out=True)
    r1 = persist_and_present(tmp_path, OutputSpec("pack", "demo"), "<pack/>")
    r2 = persist_and_present(tmp_path, OutputSpec("check", "all", next_step="supergraph fix-pack -c"), "<check/>")
    r3 = persist_and_present(tmp_path, OutputSpec("diagram", "arch", ext="mmd"), "flowchart LR\n")
    r4 = persist_and_present(tmp_path, OutputSpec("review", "HEAD"), "<review/>")
    configure_runtime_ui(compact=False, json_out=False)

    assert r1.saved_path == tmp_path / ".supergraph/context/pack_demo.xml"
    assert r2.saved_path == tmp_path / ".supergraph/reports/check_all.xml"
    assert r3.saved_path == tmp_path / ".supergraph/diagrams/diagram_arch.mmd"
    assert r4.saved_path == tmp_path / ".supergraph/diffs/review_head.xml"
    assert (tmp_path / ".supergraph/latest.xml").is_file()

    lines = [json.loads(ln) for ln in capsys.readouterr().out.strip().splitlines()]
    assert lines[1]["next_step"] == "supergraph fix-pack -c"
    assert "62%" in render_progress_bar(62.0) and "0.50" in format_instability_bar(0.5)
