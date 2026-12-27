from __future__ import annotations

import pathlib

from supergraph.analyzers.brief_compiler import build_role_brief_xml, symbolic_blast_radius
from supergraph.analyzers.journey_stripe import run_journey_matrix, scan_jane_street_boundaries, scan_stripe_reliability
from supergraph.analyzers.model_taint import run_model_xray, scan_pysa_taint
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph


def test_model_pysa_stripe_kythe_jane_street_and_brief(tmp_path: pathlib.Path) -> None:
    (tmp_path / "apps/backend").mkdir(parents=True)
    (tmp_path / "apps/web/src/05-screens").mkdir(parents=True)

    (tmp_path / "apps/backend/orders.py").write_text(
        "from enum import Enum\nfrom pathlib import Path\nfrom typing import Any\nfrom fastapi import APIRouter\n"
        "router = APIRouter(prefix='/v1/orders')\n"
        "class OrderStatus(Enum):\n    PENDING = 'pending'\n    EXPIRED = 'expired'\n"
        "def helper_a() -> int:\n    return 1\n"
        "def helper_b(payload: dict[str, Any]) -> None:\n    print(payload)\n"
        "@router.post('/pay')\n"
        "async def pay_order(user_path: str, email: str, session):\n"
        "    print(email)\n"
        "    Path(user_path).read_text()\n"
        "    async with session.begin():\n"
        "        httpx.post('https://pay.local')\n",
        encoding="utf-8",
    )
    (tmp_path / "apps/backend/caller_a.py").write_text(
        "from apps.backend.orders import helper_a\ndef run_a(): return helper_a()\n",
        encoding="utf-8",
    )
    (tmp_path / "apps/backend/caller_b.py").write_text(
        "from apps.backend.orders import helper_b\ndef run_b(): return helper_b({})\n",
        encoding="utf-8",
    )
    (tmp_path / "apps/web/src/05-screens/OrderScreen.tsx").write_text(
        "export function OrderScreen(data: any) {\n"
        "  useEffect(() => { fetch('/v1/orders/pay'); }, []);\n"
        "  const s = 'PENDING';\n"
        "  return <div>{s}</div>;\n"
        "}\n",
        encoding="utf-8",
    )

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))

    # 1. Meta Pysa Taint & Model State Machine Drift
    taints = {f.rule for f in scan_pysa_taint(sg)}
    assert "PYSA_PII_IN_LOG" in taints and "PYSA_UNTRUSTED_INPUT_SINK" in taints
    m_xml, _ = run_model_xray(sg, "Order")
    assert "EXPIRED not referenced in frontend" in m_xml

    # 2. Stripe Reliability & Jane Street Boundaries
    s_rules = {f.rule for f in scan_stripe_reliability(sg)}
    assert {"IO_INSIDE_DB_TX", "MISSING_IDEMPOTENCY_KEY", "REACT_USEEFFECT_RACE"} <= s_rules
    assert any(f.rule == "LOOSE_BOUNDARY_ANY" for f in scan_jane_street_boundaries(sg))

    # 3. Google Kythe Symbolic Blast Radius (only caller_a, not caller_b)
    callers, _ = symbolic_blast_radius(sg, "apps/backend/orders.py", "helper_a")
    caller_paths = [p for p, _ in callers]
    assert "apps/backend/caller_a.py" in caller_paths and "apps/backend/caller_b.py" not in caller_paths

    # 4. Journey & Role Brief Compiler
    j_xml, _ = run_journey_matrix(sg, "OrderScreen")
    assert "<supergraph_journey" in j_xml and "REACT_USEEFFECT_RACE" in j_xml
    b_xml, _ = build_role_brief_xml(sg, role="qa", target="Order")
    assert '<supergraph_brief role="qa"' in b_xml
