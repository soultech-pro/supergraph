from __future__ import annotations

import pathlib
import subprocess
import xml.etree.ElementTree as ET

from supergraph.analyzers.brick_scaffolder import ScaffoldRequest, run_brick_scaffolder
from supergraph.analyzers.monolith_splitter import SplitRequest, run_monolith_split
from supergraph.analyzers.semantic_review import build_semantic_review_xml
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph
from supergraph.graph.hot_graph import emit_hot_status_xml, get_hot_supergraph


def test_hot_graph_ram_hit_and_incremental_refresh(tmp_path: pathlib.Path) -> None:
    f1 = tmp_path / "alpha.py"
    f1.write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")

    _, m1 = get_hot_supergraph(tmp_path)
    _, m2 = get_hot_supergraph(tmp_path)
    assert m1 == "cold-build" and m2 == "hot-ram-hit"

    f2 = tmp_path / "beta.py"
    f2.write_text("from alpha import greet\n\ndef run() -> str:\n    return greet()\n", encoding="utf-8")
    sg3, m3 = get_hot_supergraph(tmp_path)
    assert m3.startswith("incremental(+1/-0)") and sg3.digraph.number_of_nodes() == 2
    assert 'ram_hits="2"' in emit_hot_status_xml(tmp_path)


def test_semantic_review_detects_breaking_dto_and_signature(tmp_path: pathlib.Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@test.local"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True)

    api_f = tmp_path / "router.py"
    api_f.write_text(
        "from fastapi import APIRouter\nfrom pydantic import BaseModel\n"
        "router = APIRouter(prefix='/v1/pay')\n"
        "class PayOut(BaseModel):\n    id: str\n    legacy_code: str\n"
        "def compute_fee(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    api_f.write_text(
        "from fastapi import APIRouter\nfrom pydantic import BaseModel\n"
        "router = APIRouter(prefix='/v1/pay')\n"
        "class PayOut(BaseModel):\n    id: str\n"
        "def compute_fee(amount: int, currency: str) -> int:\n    return amount\n",
        encoding="utf-8",
    )
    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    rev_xml, _ = build_semantic_review_xml(sg, base_ref="HEAD")
    assert 'risk="BREAKING_RISK"' in rev_xml
    assert "REMOVED_DTO_FIELDS: router.py::PayOut dropped legacy_code" in rev_xml
    shifts = [el.text for el in ET.fromstring(rev_xml).findall("signature_shift")]
    assert "PARAM_ARITY_SHIFT: router.py::compute_fee (1 -> 2 params)" in shifts


def test_scaffolder_and_monolith_splitter(tmp_path: pathlib.Path) -> None:
    sg0 = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    scaf_xml, _ = run_brick_scaffolder(sg0, ScaffoldRequest(kind="feature", name="WalletTopup", domain="payments", apply=True))
    assert 'applied="true"' in scaf_xml and (tmp_path / "src/domains/payments/use_case.py").is_file()

    mono = tmp_path / "src/domains/payments/monolith_service.py"
    mono.write_text(
        "from __future__ import annotations\nimport math\n\n"
        "TAX_RATE = 0.2\n\n"
        "def _round_tax(v: float) -> int:\n    return int(math.ceil(v))\n\n"
        "def calc_tax(amount: int) -> int:\n    return _round_tax(amount * TAX_RATE)\n\n"
        "def _fmt_tag(s: str) -> str:\n    return s.strip().upper()\n\n"
        "def build_invoice_tag(raw: str) -> str:\n    return f'INV-{_fmt_tag(raw)}'\n",
        encoding="utf-8",
    )
    caller = tmp_path / "src/domains/payments/caller.py"
    caller.write_text(
        "from src.domains.payments.monolith_service import build_invoice_tag, calc_tax\n\n"
        "def run_both() -> tuple[int, str]:\n    return calc_tax(100), build_invoice_tag('ab')\n",
        encoding="utf-8",
    )
    sg1 = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    sp_xml, _ = run_monolith_split(sg1, SplitRequest(rel_path="src/domains/payments/monolith_service.py", cluster_idx=2, apply=True))
    assert 'status="applied_and_verified"' in sp_xml
