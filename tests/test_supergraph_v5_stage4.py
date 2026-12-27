from __future__ import annotations

import pathlib
import subprocess

from supergraph.analyzers.git_stack import run_stacked_diffs
from supergraph.analyzers.infra_graph import run_infra_audit
from supergraph.config import SupergraphConfig
from supergraph.graph.builder import build_repo_supergraph


def test_infra_docker_compose_and_three_tier_env_parity(tmp_path: pathlib.Path) -> None:
    (tmp_path / "Dockerfile").write_text(
        "FROM python:latest\nENV API_SECRET=supersecretvalue123\nCMD [\"python\", \"app.py\"]\n",
        encoding="utf-8",
    )
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n"
        "  api:\n"
        "    image: my-api:1.0\n"
        "    ports:\n"
        "      - '8000:8000'\n"
        "    depends_on:\n"
        "      - postgres\n"
        "    environment:\n"
        "      - DATABASE_URL=postgres://db\n"
        "  postgres:\n"
        "    image: postgres:16\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "import os\nDB = os.getenv('DATABASE_URL')\nKEY = os.getenv('MISSING_COMPOSE_KEY')\n",
        encoding="utf-8",
    )

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    xml_out, d2_out, _, crit = run_infra_audit(sg)
    assert crit == 1
    assert "DOCKER_SECRET_IN_LAYER" in xml_out
    assert "DOCKER_RUNS_AS_ROOT" in xml_out
    assert "ENV_MISSING_IN_COMPOSE" in xml_out and "MISSING_COMPOSE_KEY" in xml_out
    assert 'api -> postgres: "depends_on"' in d2_out


def test_stacked_micro_diffs_plan(tmp_path: pathlib.Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@test.local"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True)
    (tmp_path / "src/domain").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "src/domain/model.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_model.py").write_text("def test_x(): assert True\n", encoding="utf-8")

    sg = build_repo_supergraph(SupergraphConfig.load(tmp_path))
    st_xml, _ = run_stacked_diffs(sg, apply=False)
    assert 'stacks="2"' in st_xml and "layer1_domain_dto_quarks" in st_xml and "layer7_tests" in st_xml
