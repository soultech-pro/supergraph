from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.config import SupergraphConfig
from supergraph.graph.builder import RepoSupergraph


@dataclass(frozen=True)
class ScaffoldRequest:
    kind: str
    name: str
    domain: str = "core"
    apply: bool = False


def _to_snake(raw: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw.strip().replace("-", "_"))
    return re.sub(r"[^a-zA-Z0-9_]+", "_", s1).lower().strip("_") or "unit"


def _to_pascal(snake: str) -> str:
    return "".join(part.capitalize() for part in snake.split("_") if part)


def _be_slice_files(dom: str, snake: str, pascal: str) -> dict[str, str]:
    base = f"src/domains/{dom}"
    return {
        f"{base}/dto.py": (
            f"from __future__ import annotations\nfrom pydantic import BaseModel\n\n"
            f"class {pascal}CreateRequest(BaseModel):\n    title: str\n\n"
            f"class {pascal}Response(BaseModel):\n    id: str\n    title: str\n"
        ),
        f"{base}/repository.py": (
            f"from __future__ import annotations\nfrom typing import Protocol\nfrom .dto import {pascal}CreateRequest, {pascal}Response\n\n"
            f"class {pascal}RepositoryProtocol(Protocol):\n"
            f"    async def create(self, req: {pascal}CreateRequest) -> {pascal}Response: ...\n"
        ),
        f"{base}/use_case.py": (
            f"from __future__ import annotations\nfrom .dto import {pascal}CreateRequest, {pascal}Response\nfrom .repository import {pascal}RepositoryProtocol\n\n"
            f"class Create{pascal}UseCase:\n"
            f"    def __init__(self, repo: {pascal}RepositoryProtocol) -> None:\n        self._repo = repo\n\n"
            f"    async def execute(self, req: {pascal}CreateRequest) -> {pascal}Response:\n        return await self._repo.create(req)\n"
        ),
        f"{base}/{snake}_router.py": (
            f"from __future__ import annotations\nfrom fastapi import APIRouter, Depends\nfrom .dto import {pascal}CreateRequest, {pascal}Response\n\n"
            f"router = APIRouter(prefix='/v1/{dom}/{snake}')\n\n"
            f"@router.post('/create', response_model={pascal}Response)\n"
            f"async def create_{snake}(body: {pascal}CreateRequest, current_user: object = Depends(lambda: 'auth')) -> {pascal}Response:\n"
            f"    return {pascal}Response(id='1', title=body.title)\n"
        ),
        f"{base}/__init__.py": (
            f"from .dto import {pascal}CreateRequest as {pascal}CreateRequest, {pascal}Response as {pascal}Response\n"
            f"from .use_case import Create{pascal}UseCase as Create{pascal}UseCase\n"
        ),
        f"tests/test_{dom}_{snake}.py": (
            f"from src.domains.{dom}.dto import {pascal}CreateRequest\n\n"
            f"def test_{snake}_dto_valid() -> None:\n    req = {pascal}CreateRequest(title='ok')\n    assert req.title == 'ok'\n"
        ),
    }


def _fe_sdk_and_screen_files(cfg: SupergraphConfig, dom: str, snake: str, pascal: str, mode: str) -> dict[str, str]:
    ds_pkg = cfg.design_system_pkg or "@astryxdesign/core"
    btn_imp = f"import {{ Button }} from '{ds_pkg}/button';\n" if cfg.design_system_pkg else ""
    btn_tag = f"<Button onClick={{onSubmit}}>{{t('{dom}.{snake}_submit')}}</Button>" if cfg.design_system_pkg else f"<button type=\"button\" aria-label=\"Submit\" onClick={{onSubmit}}>Submit</button>"
    sdk = {
        f"apps/web/src/domains/{dom}/{snake}Api.ts": (
            f"export interface {pascal}Response {{ id: string; title: string; }}\n\n"
            f"export async function create{pascal}(title: string): Promise<{pascal}Response> {{\n"
            f"  return apiClient.post<{pascal}Response>('/v1/{dom}/{snake}/create', {{ title }});\n}}\n"
        ),
    }
    scr = {
        f"apps/web/src/domains/{dom}/05-screens/{pascal}Screen.tsx": (
            f"{btn_imp}export interface {pascal}ScreenProps {{\n  isLoading?: boolean;\n  error?: string | null;\n  items: Array<{{ id: string; title: string }}>;\n  onSubmit: () => void;\n}}\n\n"
            f"export function {pascal}Screen(props: {pascal}ScreenProps) {{\n"
            f"  if (props.isLoading) return <div role=\"status\">Loading Skeleton...</div>;\n"
            f"  if (props.error) return <div role=\"alert\">{{props.error}}</div>;\n"
            f"  if (props.items.length === 0) return <div>Empty {pascal}</div>;\n"
            f"  return <section>{btn_tag}</section>;\n}}\n"
        ),
        f"apps/web/src/domains/{dom}/index.ts": f"export {{ {pascal}Screen }} from './05-screens/{pascal}Screen';\n",
    }
    if mode == "fe-sdk":
        return sdk
    return scr if mode == "fe-screen" else {**sdk, **scr}


def _locale_and_extra_templates(cfg: SupergraphConfig, req: ScaffoldRequest, snake: str, pascal: str) -> dict[str, str]:
    if req.kind == "go-pkg":
        return {
            f"internal/{snake}/{snake}.go": f"package {snake}\n\ntype {pascal}Service struct{{}}\n\nfunc New{pascal}Service() *{pascal}Service {{ return &{pascal}Service{{}} }}\n",
            f"internal/{snake}/{snake}_test.go": f"package {snake}\n\nimport \"testing\"\n\nfunc TestNew{pascal}Service(t *testing.T) {{\n\tif New{pascal}Service() == nil {{ t.Fatal(\"nil\") }}\n}}\n",
        }
    if req.kind == "py-analyzer":
        return {
            f"supergraph/analyzers/{snake}.py": f"from __future__ import annotations\nfrom supergraph.graph.builder import RepoSupergraph\n\ndef run_{snake}(sg: RepoSupergraph) -> tuple[str, list[str]]:\n    return '<{snake} nodes=\"' + str(sg.digraph.number_of_nodes()) + '\"/>\\n', ['Ready']\n",
            f"tests/test_{snake}.py": f"def test_{snake}_placeholder() -> None:\n    assert True\n",
        }
    if req.kind in ("be-slice", "fe-sdk", "fe-screen"):
        return _be_slice_files(req.domain, snake, pascal) if req.kind == "be-slice" else _fe_sdk_and_screen_files(cfg, req.domain, snake, pascal, req.kind)
    # Default: full cross-stack 'feature' vertical slice + en/ru subdomain locales
    locs = {
        f"locales/en/{req.domain}.json": json.dumps({f"{snake}_submit": f"Create {pascal}"}, indent=2) + "\n",
        f"locales/ru/{req.domain}.json": json.dumps({f"{snake}_submit": f"[TODO:ru] Create {pascal}"}, indent=2, ensure_ascii=False) + "\n",
    }
    return {**_be_slice_files(req.domain, snake, pascal), **_fe_sdk_and_screen_files(cfg, req.domain, snake, pascal, "both"), **locs}


def _persist_scaffold_plan(root: pathlib.Path, plan: dict[str, str], apply: bool) -> tuple[list[str], list[str]]:
    written, skipped = [], []
    for rel, content in sorted(plan.items()):
        fp = root / rel
        if fp.exists():
            skipped.append(rel)
            continue
        written.append(rel)
        if apply:
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
    return written, skipped


def run_brick_scaffolder(sg: RepoSupergraph, req: ScaffoldRequest) -> tuple[str, list[str]]:
    """Deterministically stamp atomic bricks or full vertical feature slices (DTO+Repo+UC+Router+SDK+Screen+Tests+i18n)."""
    snake = _to_snake(req.name)
    pascal = _to_pascal(snake)
    plan = _locale_and_extra_templates(sg.cfg, req, snake, pascal)
    written, skipped = _persist_scaffold_plan(sg.cfg.root, plan, req.apply)

    out = [f'<supergraph_scaffold kind="{escape(req.kind)}" name="{escape(snake)}" domain="{escape(req.domain)}" applied="{str(req.apply).lower()}" generated="{len(written)}" skipped_existing="{len(skipped)}">']
    for rel in written:
        lines_cnt = len(plan[rel].splitlines())
        out.append(f'  <brick_file path="{escape(rel)}" status="{"created" if req.apply else "preview"}" lines="{lines_cnt}"/>')
    for rel in skipped:
        out.append(f'  <brick_file path="{escape(rel)}" status="skipped_exists"/>')
    out.append("</supergraph_scaffold>\n")

    verb = "Created" if req.apply else "Previewed"
    summary = [f"{verb}: [bold green]{len(written)}[/bold green] brick file(s) for [bold cyan]{req.kind}:{pascal}[/bold cyan] (domain={req.domain}, skipped={len(skipped)})"]
    return "\n".join(out), summary
