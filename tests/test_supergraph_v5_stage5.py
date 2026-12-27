from __future__ import annotations

import pathlib

from supergraph.analyzers.harvester import harvest_donor_atlas, harvest_transplant_passport
from supergraph.analyzers.lego_ops import run_lego_move, run_lego_swap, run_lego_unify
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph


def test_harvester_atlas_and_transplant_passport(tmp_path: pathlib.Path) -> None:
    donor = tmp_path / "donor_repo"
    local = tmp_path / "local_repo"
    (donor / "src").mkdir(parents=True)
    (local / "src").mkdir(parents=True)

    (donor / "src/pricing.py").write_text(
        "import math\n\n" + "\n".join(f"def helper_{i}(x: int) -> int:\n    return x + {i}" for i in range(6)) + "\n",
        encoding="utf-8",
    )
    (local / "src/billing.py").write_text("def charge(v: int) -> int:\n    return v\n", encoding="utf-8")

    atlas_xml, _ = harvest_donor_atlas(str(donor))
    assert "<supergraph_harvest_atlas" in atlas_xml and "src/pricing.py" in atlas_xml

    local_sg = build_repo_supergraph(SupergraphConfig.load(local))
    pass_xml, _ = harvest_transplant_passport(local_sg, str(donor), "pricing")
    assert "<supergraph_transplant_passport" in pass_xml and "helper_0" in pass_xml


def test_lego_unify_move_and_swap(tmp_path: pathlib.Path) -> None:
    (tmp_path / "src/orders").mkdir(parents=True)
    (tmp_path / "src/billing").mkdir(parents=True)
    (tmp_path / "src/shared").mkdir(parents=True)

    shared_code = "\n".join(f"def validate_item_{i}(val: str, limit: int) -> bool:\n    return len(val.strip()) > limit + {i}" for i in range(10)) + "\n"
    (tmp_path / "src/orders/validator.py").write_text(shared_code, encoding="utf-8")
    (tmp_path / "src/billing/validator.py").write_text(shared_code, encoding="utf-8")
    (tmp_path / "src/orders/use_case.py").write_text(
        "from src.orders.validator import validate_item_0\n\ndef run() -> bool:\n    return validate_item_0('abc', 1)\n",
        encoding="utf-8",
    )
    (tmp_path / "src/shared/cache_proto.py").write_text(
        "from typing import Protocol\n\nclass CachePort(Protocol):\n    def get_val(self, k: str) -> str: ...\n\n"
        "class MemoryCache:\n    def get_val(self, k: str) -> str:\n        return k\n",
        encoding="utf-8",
    )

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    uni_xml, _ = run_lego_unify(sg, threshold=0.55)
    assert "src/orders/validator.py" in uni_xml and "src/billing/validator.py" in uni_xml

    swap_xml, _ = run_lego_swap(sg, "CachePort")
    assert 'class="MemoryCache"' in swap_xml and 'match="structural-protocol-match"' in swap_xml

    mv_xml, _ = run_lego_move(sg, "src/orders/validator.py", "src/shared/validator.py", apply=True)
    assert 'status="moved_and_verified"' in mv_xml
    assert "from src.shared.validator import validate_item_0" in (tmp_path / "src/orders/use_case.py").read_text(encoding="utf-8")
