from __future__ import annotations

import json
import pathlib

from supergraph.analyzers.brick_radar import run_brick_radar
from supergraph.analyzers.brick_spec import build_brick_spec_xml
from supergraph.analyzers.clean_code import run_clean_code_audit
from supergraph.analyzers.domain_i18n import audit_domain_boundaries, audit_subdomain_i18n
from supergraph.analyzers.flow_tracer import build_atlas_artifacts, build_flow_artifacts
from supergraph.analyzers.i18n_sync import sync_i18n_catalogs
from supergraph.analyzers.ledger_hub import build_cross_stack_ledger
from supergraph.analyzers.package_adoption import run_package_adoption
from supergraph.analyzers.security_contracts import run_contracts_v2_audit, run_security_audit
from supergraph.analyzers.ux_auditor import run_ux_audit
from supergraph.analyzers.workflows import apply_search_replace_blocks
from supergraph.config import SupergraphConfig
from supergraph.emitters.xml_emitter import emit_repo_map_xml
from supergraph.graph.builder import build_repo_supergraph
from supergraph.workspace import ensure_project_workspace, make_slug

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_self_clean_code_zero_findings() -> None:
    sg = build_repo_supergraph(SupergraphConfig.load(REPO_ROOT))
    findings = run_clean_code_audit(sg)
    assert findings == [], f"Expected 0 Clean Code findings on supergraph, got: {findings}"
    assert 'preset="universal"' in emit_repo_map_xml(sg)
    assert build_flow_artifacts(sg, ["supergraph/cli.py"], "cmd_pack", raw_targets=["cmd_pack"]).depths
    assert "<supergraph_atlas" in build_atlas_artifacts(sg)[0]


def test_three_tier_apply_exact_fuzzy_and_anchor(tmp_path: pathlib.Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text("def calc(x: int) -> int:\n    val = x + 1\n    return val\n", encoding="utf-8")
    patch = (
        "<<<FILE mod.py\n<<<SEARCH\n"
        "002|   val = x + 1\n003|   return val\n"
        "===\n"
        "002|   val = x * 2\n003|   return val\n>>>"
    )
    ok, _ = apply_search_replace_blocks(tmp_path, patch)
    assert ok and "    val = x * 2\n" in target.read_text(encoding="utf-8")


def test_ddd_boundaries_and_i18n_sync(tmp_path: pathlib.Path) -> None:
    (tmp_path / "src/domains/auth").mkdir(parents=True)
    (tmp_path / "src/domains/billing").mkdir(parents=True)
    (tmp_path / "locales/en").mkdir(parents=True)
    (tmp_path / "locales/ru").mkdir(parents=True)

    (tmp_path / "src/domains/auth/secret_repo.py").write_text("def find_token() -> str:\n    return 'ok'\n", encoding="utf-8")
    (tmp_path / "src/domains/billing/service.py").write_text(
        "from src.domains.auth.secret_repo import find_token\n\ndef pay() -> str:\n    return _('billing.new_code_key') + find_token()\n",
        encoding="utf-8",
    )
    (tmp_path / "locales/en/billing.json").write_text(json.dumps({"pay_btn": "Pay", "title": "Billing"}), encoding="utf-8")
    (tmp_path / "locales/ru/billing.json").write_text(json.dumps({"pay_btn": "Оплатить"}), encoding="utf-8")

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    b_xml, _, viols = audit_domain_boundaries(sg)
    i_xml, _ = audit_subdomain_i18n(sg)
    assert viols == 1 and "secret_repo.py" in b_xml
    assert 'domain="billing" lang="ru" count="1"' in i_xml

    sync_xml, _ = sync_i18n_catalogs(sg, dry_run=False)
    ru_after = json.loads((tmp_path / "locales/ru/billing.json").read_text(encoding="utf-8"))
    assert "updated_catalogs=" in sync_xml
    assert ru_after["title"] == "[TODO:ru] Billing"


def test_appsec_contracts_ux_bricks_adoption_and_spec(tmp_path: pathlib.Path) -> None:
    (tmp_path / "apps/backend").mkdir(parents=True)
    (tmp_path / "apps/web/src/05-screens").mkdir(parents=True)
    ds_dir = tmp_path / "node_modules/@astryxdesign/core"
    ds_dir.mkdir(parents=True)

    (ds_dir / "package.json").write_text(
        json.dumps({"name": "@astryxdesign/core", "exports": {"./button": "./button.js", "./modal": "./modal.js", "./skeleton": "./skeleton.js"}}),
        encoding="utf-8",
    )
    (ds_dir / "index.d.ts").write_text(
        "export interface ButtonProps { variant?: 'primary' | 'ghost'; size?: 'sm' | 'md'; }\n"
        "export declare function Button(props: ButtonProps): any;\n"
        "export declare function Skeleton(): any;\n",
        encoding="utf-8",
    )

    (tmp_path / "apps/backend/orders_router.py").write_text(
        "from fastapi import APIRouter, HTTPException\nfrom pydantic import BaseModel\n"
        "router = APIRouter(prefix='/v1/orders')\n"
        "class OrderBody(BaseModel):\n    amount: int\n"
        "class OrderResponse(BaseModel):\n    id: int\n    password_hash: str\n"
        "def todo_helper():\n    pass\n"
        "@router.post('/create', response_model=OrderResponse)\n"
        "def create_order(body: OrderBody):\n"
        "    raise HTTPException(status_code=409, detail='duplicate')\n",
        encoding="utf-8",
    )
    (tmp_path / "apps/web/src/05-screens/OrderScreen.tsx").write_text(
        "interface OrderDto { id: number; missing_be_field: string; }\n"
        "export function OrderScreen() {\n"
        "  const submit = () => apiClient.post<OrderDto>('/v1/orders/create', { amount: 10 });\n"
        "  return <div onClick={submit} style={{ color: '#ff0055' }}><button>Pay</button><img src='/logo.png' /></div>;\n"
        "}\n",
        encoding="utf-8",
    )

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    assert sg.cfg.preset == "astryx"
    sec_xml, _, crit_high = run_security_audit(sg)
    con_xml, _, drifts = run_contracts_v2_audit(sg)
    ux_xml, _, ux_cnt = run_ux_audit(sg)
    bricks_xml, _ = run_brick_radar(sg)
    adopt_xml, _ = run_package_adoption(sg, "@astryxdesign/core")
    ledger_xml, _ = build_cross_stack_ledger(sg, "orders")
    spec_xml, _ = build_brick_spec_xml(sg, "apps/web/src/05-screens/OrderScreen.tsx", goal="Migrate to Astryx Button & Skeleton")

    assert crit_high >= 2 and "SENSITIVE_DTO_EXPOSURE" in sec_xml
    assert drifts == 1 and 'be_error_codes="409"' in con_xml
    assert ux_cnt >= 3 and "UX_MISSING_LOADING_STATE" in ux_xml
    assert "MISSING_FE_SDK_BRICK" in bricks_xml and "HOLLOW_STUB_FUNCTION" in bricks_xml
    assert "ButtonProps" in adopt_xml and "provides Button brick" in adopt_xml
    assert "/v1/orders/create" in ledger_xml
    assert "ButtonProps" in spec_xml


def test_workspace_slug_and_gitignore(tmp_path: pathlib.Path) -> None:
    ws = ensure_project_workspace(tmp_path)
    assert (ws / ".gitignore").is_file()
    assert make_slug("apps/web/OrderScreen.tsx:submit") == "apps_web_orderscreen.tsx_submit"
