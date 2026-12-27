from __future__ import annotations

import json

from supergraph.analyzers.tool_orchestrator import (
    emit_d2_diagram,
    parse_gitleaks_json,
    parse_osv_reachable,
    run_doctor_check,
)


def test_doctor_and_d2_and_parsers() -> None:
    doc_xml, _ = run_doctor_check()
    assert "<supergraph_doctor" in doc_xml and 'name="osv-scanner"' in doc_xml

    osv_sample = json.dumps({
        "results": [{
            "packages": [
                {"package": {"name": "requests"}, "vulnerabilities": [{"id": "CVE-2026-0001"}]},
                {"package": {"name": "unused-pkg"}, "vulnerabilities": [{"id": "CVE-2026-0002"}]},
            ]
        }]
    })
    parsed = parse_osv_reachable(osv_sample, {"requests", "fastapi"})
    assert parsed == [("requests", "CVE-2026-0001", True), ("unused-pkg", "CVE-2026-0002", False)]

    gl_sample = json.dumps([{"File": "config.py", "StartLine": 12, "RuleID": "generic-api-key"}])
    assert parse_gitleaks_json(gl_sample) == [("config.py", 12, "generic-api-key")]

    d2 = emit_d2_diagram("Demo", [("api/router.py", "db/repo.py", "calls")])
    assert "direction: right" in d2 and 'api_router_py -> db_repo_py: "calls"' in d2
