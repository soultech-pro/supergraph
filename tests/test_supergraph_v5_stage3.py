from __future__ import annotations

import pathlib

from supergraph.analyzers.evolution import analyze_code_evolution, emit_evolution_xml
from supergraph.analyzers.graph_mri import evaluate_fitness_functions, run_graph_mri
from supergraph.analyzers.mission_pack import select_task_ppr_seeds
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_graph_mri_ppr_and_evolution_on_self() -> None:
    sg = build_repo_supergraph(SupergraphConfig.load(REPO_ROOT))
    mri_xml, _ = run_graph_mri(sg)
    assert "<supergraph_mri" in mri_xml and "<louvain_communities>" in mri_xml
    assert evaluate_fitness_functions(sg) == []

    ppr_seeds = select_task_ppr_seeds(sg, "security audit sql injection", max_seeds=4)
    assert ppr_seeds and any("security" in s for s in ppr_seeds)

    evo_xml = emit_evolution_xml(analyze_code_evolution(sg, days=90))
    assert "<evolution_forensics" in evo_xml
