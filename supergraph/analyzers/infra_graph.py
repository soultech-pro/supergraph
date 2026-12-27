from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from supergraph.analyzers.tool_orchestrator import emit_d2_diagram
from supergraph.graph.builder import RepoSupergraph
from supergraph.parsers.contract_linker import audit_env_and_i18n

_SECRET_ENV_RE = re.compile(r"(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY)\s*=\s*['\"]?[A-Za-z0-9_\-./]{8,}", re.IGNORECASE)
_COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")


@dataclass
class ComposeService:
    name: str
    image: str = ""
    ports: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    env_vars: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class InfraFinding:
    severity: str
    rule: str
    file: str
    detail: str


def _check_dockerfile_line(rel_path: str, ln: str) -> list[InfraFinding]:
    head = ln.split()[0].upper()
    out: list[InfraFinding] = []
    if head == "FROM":
        img = ln.split()[1] if len(ln.split()) > 1 else ""
        if ":latest" in img.lower() or ":" not in img:
            out.append(InfraFinding("warn", "DOCKER_UNPINNED_BASE_IMAGE", rel_path, f"Unpinned base image: '{ln}'"))
    elif head in ("ENV", "ARG") and _SECRET_ENV_RE.search(ln):
        out.append(InfraFinding("critical", "DOCKER_SECRET_IN_LAYER", rel_path, "Hardcoded secret literal inside Dockerfile ENV/ARG"))
    return out


def _parse_dockerfile_issues(rel_path: str, text: str) -> list[InfraFinding]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    heads = {ln.split()[0].upper() for ln in lines}
    out: list[InfraFinding] = []
    for ln in lines:
        out.extend(_check_dockerfile_line(rel_path, ln))
    if "USER" not in heads:
        out.append(InfraFinding("warn", "DOCKER_RUNS_AS_ROOT", rel_path, "Dockerfile missing non-root USER instruction"))
    if "HEALTHCHECK" not in heads:
        out.append(InfraFinding("info", "DOCKER_MISSING_HEALTHCHECK", rel_path, "Dockerfile missing HEALTHCHECK instruction"))
    return out


def _extract_env_name(raw_line: str) -> str:
    clean = raw_line.lstrip("- ").strip().strip("'\"")
    if "=" in clean:
        return clean.split("=", 1)[0].strip()
    if ":" in clean:
        return clean.split(":", 1)[0].strip()
    return clean if clean.isupper() else ""


def _apply_compose_prop(svc: ComposeService, section: str, stripped: str) -> None:
    val = stripped.lstrip("- ").strip().strip("'\"")
    if section == "ports" and val:
        svc.ports.append(val)
    elif section == "depends_on" and val:
        svc.depends_on.append(val.split(":", 1)[0].strip())
    elif section == "environment":
        ev = _extract_env_name(stripped)
        if ev:
            svc.env_vars.append(ev)


def _step_compose_state(state: list, raw: str, services: list[ComposeService]) -> None:
    indent = len(raw) - len(raw.lstrip(" "))
    st = raw.strip()
    if indent == 0:
        state[:] = [st == "services:", None, ""]
    elif state[0] and indent == 2 and st.endswith(":"):
        svc = ComposeService(name=st[:-1].strip())
        services.append(svc)
        state[1], state[2] = svc, ""
    elif state[1] is not None and indent == 4:
        key, _, rest = st.partition(":")
        state[2] = key.strip()
        if state[2] == "image" and rest.strip():
            state[1].image = rest.strip().strip("'\"")
    elif state[1] is not None and indent >= 6:
        _apply_compose_prop(state[1], state[2], st)


def _parse_compose_file(text: str) -> list[ComposeService]:
    services: list[ComposeService] = []
    state: list = [False, None, ""]
    for raw in text.splitlines():
        if raw.strip() and not raw.lstrip().startswith("#"):
            _step_compose_state(state, raw, services)
    return services


def _collect_docker_and_compose(root: pathlib.Path) -> tuple[list[ComposeService], list[InfraFinding]]:
    services: list[ComposeService] = []
    findings: list[InfraFinding] = []
    for df in sorted(root.glob("**/Dockerfile*")):
        if ".git" in df.parts or "node_modules" in df.parts or not df.is_file():
            continue
        rel = str(df.relative_to(root)).replace("\\", "/")
        findings.extend(_parse_dockerfile_issues(rel, df.read_text(encoding="utf-8", errors="ignore")))
    for cname in _COMPOSE_NAMES:
        cp = root / cname
        if cp.is_file():
            services.extend(_parse_compose_file(cp.read_text(encoding="utf-8", errors="ignore")))
    return services, findings


def _check_three_tier_env_parity(sg: RepoSupergraph, services: list[ComposeService]) -> list[InfraFinding]:
    if not services:
        return []
    env_info, _ = audit_env_and_i18n(sg.cfg, list(sg.ts_files.values()), list(sg.py_files.values()), list(sg.go_files.values()))
    compose_envs = {ev for s in services for ev in s.env_vars}
    out: list[InfraFinding] = []
    for ev in sorted(env_info["usages"]):
        if ev not in compose_envs:
            out.append(InfraFinding("warn", "ENV_MISSING_IN_COMPOSE", "docker-compose", f"Code reads ENV '{ev}' which is not passed in docker-compose environment"))
    return out[:25]


def run_infra_audit(sg: RepoSupergraph) -> tuple[str, str, list[str], int]:
    """Docker & Runtime Graph: Compose topology, 3-tier ENV parity (Code <-> .env <-> Compose) & Dockerfile hardening."""
    services, findings = _collect_docker_and_compose(sg.cfg.root)
    findings.extend(_check_three_tier_env_parity(sg, services))
    d2_edges = [(s.name, dep, "depends_on") for s in services for dep in s.depends_on]
    d2_text = emit_d2_diagram("Docker Runtime Topology", d2_edges) if d2_edges else ""

    crit = sum(1 for f in findings if f.severity == "critical")
    out = [f'<supergraph_infra services="{len(services)}" findings="{len(findings)}" critical="{crit}">', "  <runtime_services>"]
    for s in services:
        out.append(f'    <service name="{escape(s.name)}" image="{escape(s.image)}" ports="{escape(",".join(s.ports))}" depends_on="{escape(",".join(s.depends_on))}" env_count="{len(s.env_vars)}"/>')
    out.extend(["  </runtime_services>", "  <infra_findings>"])
    for f in findings:
        out.append(f'    <finding severity="{f.severity}" rule="{f.rule}" file="{escape(f.file)}">{escape(f.detail)}</finding>')
    out.extend(["  </infra_findings>", "</supergraph_infra>\n"])

    col = "red" if crit else ("yellow" if findings else "green")
    summary = [f"Runtime Services: [bold cyan]{len(services)}[/bold cyan] · Infra Findings: [bold {col}]{len(findings)}[/bold {col}] (Critical: [bold {col}]{crit}[/bold {col}])"]
    return "\n".join(out), d2_text, summary, crit
