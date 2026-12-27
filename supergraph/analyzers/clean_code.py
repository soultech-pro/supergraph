from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from supergraph.graph.builder import RepoSupergraph
from supergraph.analyzers.polyglot_rules import check_go_senior_rules, check_py_senior_rules, check_ts_senior_rules
from supergraph.parsers.contract_linker import RestContractLink, audit_env_and_i18n

UI_ROLES = frozenset({"FE_01_Atom", "FE_02_Molecule", "FE_03_Organism", "FE_04_Template", "FE_05_Screen"})
PROTOCOL_SHARED_METHODS = frozenset({"create_payload", "verify_external_proof", "get_wallet", "create_ticket"})


@dataclass
class AuditFinding:
    severity: str
    rule: str
    file: str
    line: int
    message: str


def _check_syntax_and_cycles(sg: RepoSupergraph, in_scope) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    for p, pf in sg.py_files.items():
        if in_scope(p) and pf.syntax_error:
            out.append(AuditFinding("error", "PY_SYNTAX_ERROR", p, 1, pf.syntax_error))
    for cyc in sg.find_cycles():
        if any(in_scope(n) for n in cyc):
            out.append(AuditFinding("error", "CIRCULAR_DEPENDENCY", cyc[0], 1, " -> ".join(cyc + [cyc[0]])))
    return out


def _check_layer_boundaries(sg: RepoSupergraph, in_scope) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    for u, v, data in sg.digraph.edges(data=True):
        if data.get("kind") != "import" or not in_scope(u) or "test" in u.lower():
            continue
        for src_l, bad_l in sg.cfg.layer_forbidden_rules:
            if src_l in u and bad_l in v:
                out.append(AuditFinding("error", "LAYER_BOUNDARY_VIOLATION", u, 1, f"Layer '{src_l}' must not import '{bad_l}' ({v})"))
    return out


def _find_matching_http_and_route(fe_tf, be_pf, c: RestContractLink):
    hc = next((h for h in fe_tf.http_calls if h.caller_fn == c.fe_fn and h.payload_keys), None)
    rt = next((r for r in be_pf.routes if r.handler == c.be_handler and r.body_model), None)
    return hc, rt


def _verify_contract_dto(sg: RepoSupergraph, c: RestContractLink) -> AuditFinding | None:
    fe_tf = sg.ts_files.get(c.fe_file)
    be_pf = sg.py_files.get(c.be_file or "")
    if not fe_tf or not be_pf:
        return None
    hc, rt = _find_matching_http_and_route(fe_tf, be_pf, c)
    if not hc or not rt or rt.body_model not in be_pf.pydantic_models:
        return None
    be_fields = set(be_pf.pydantic_models[rt.body_model])
    unknown = [k for k in hc.payload_keys if k not in be_fields]
    if not unknown:
        return None
    return AuditFinding("error", "SCHEMA_FIELD_DRIFT", c.fe_file, hc.lineno, f"FE '{c.fe_fn}' sends {unknown} absent in '{rt.body_model}'")


def _check_rest_and_dto_drift(sg: RepoSupergraph, in_scope) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    for c in sg.contracts:
        if not in_scope(c.fe_file):
            continue
        if c.be_file is None:
            out.append(AuditFinding("warn", "UNMATCHED_REST_ENDPOINT", c.fe_file, 1, f"{c.fe_fn} calls {c.method} {c.fe_endpoint} -> no backend route"))
            continue
        drift = _verify_contract_dto(sg, c)
        if drift:
            out.append(drift)
    return out


def _audit_ts_symbols(p: str, tf, cfg, active: bool, clones: dict[str, list[str]]) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    for s in tf.symbols:
        if s.norm_ast_hash:
            clones[f"ts:{s.norm_ast_hash}"].append(f"{p}:{s.lineno}({s.name})")
        if not active:
            continue
        if s.complexity > cfg.max_fn_complexity:
            out.append(AuditFinding("warn", "HIGH_COMPLEXITY_TS", p, s.lineno, f"'{s.name}' has cyclomatic complexity {s.complexity} (limit {cfg.max_fn_complexity})"))
        if s.params_count > cfg.max_fn_params:
            out.append(AuditFinding("info", "TOO_MANY_PARAMS", p, s.lineno, f"'{s.name}' takes {s.params_count} parameters (limit {cfg.max_fn_params})"))
    return out


def _audit_single_ts_file(p: str, tf, cfg, in_scope, clones: dict[str, list[str]]) -> list[AuditFinding]:
    if tf.role == "FE_Test":
        return []
    active = bool(in_scope(p))
    out: list[AuditFinding] = []
    is_barrel = cfg.is_barrel_path(p)
    if active and not is_barrel and tf.lines > cfg.max_file_lines_fe:
        out.append(AuditFinding("warn", "OVERSIZED_FILE_FE", p, 1, f"File has {tf.lines} lines (limit {cfg.max_file_lines_fe}); decompose into smaller atomic units"))
    if active and tf.role in UI_ROLES and tf.hardcoded_hex:
        sample = ", ".join(f"{hx}@L{ln}" for hx, ln in tf.hardcoded_hex[:4])
        out.append(AuditFinding("warn", "HARDCODED_UI_HEX", p, tf.hardcoded_hex[0][1], f"{len(tf.hardcoded_hex)} hardcoded #hex in UI ({sample})"))
    out.extend(_audit_ts_symbols(p, tf, cfg, active, clones))
    return out


def _record_py_clone_and_method(p: str, s, clones: dict[str, list[str]], methods: dict[str, list[tuple[str, int]]]) -> None:
    if s.norm_ast_hash:
        clones[f"py:{s.norm_ast_hash}"].append(f"{p}:{s.lineno}({s.name})")
    short_m = s.name.split(".")[-1]
    if s.kind == "method" and not short_m.startswith("_") and short_m not in PROTOCOL_SHARED_METHODS:
        methods[short_m].append((f"{p}::{s.name}", s.lineno))


def _audit_py_symbol_limits(p: str, s, cfg) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    if s.complexity > cfg.max_fn_complexity:
        out.append(AuditFinding("warn", "HIGH_COMPLEXITY_PY", p, s.lineno, f"'{s.name}' has cyclomatic complexity {s.complexity} (limit {cfg.max_fn_complexity})"))
    if not s.is_entrypoint and s.params_count > cfg.max_fn_params:
        out.append(AuditFinding("info", "TOO_MANY_PARAMS", p, s.lineno, f"'{s.name}' takes {s.params_count} parameters (limit {cfg.max_fn_params})"))
    return out


def _audit_single_py_file(p: str, pf, cfg, in_scope, clones: dict[str, list[str]], methods: dict[str, list[tuple[str, int]]]) -> list[AuditFinding]:
    if pf.role == "BE_Test":
        return []
    active = bool(in_scope(p))
    out: list[AuditFinding] = []
    if active and pf.lines > cfg.max_file_lines_be:
        out.append(AuditFinding("warn", "OVERSIZED_FILE_BE", p, 1, f"Backend module has {pf.lines} lines (limit {cfg.max_file_lines_be}); split responsibilities"))
    for s in pf.symbols:
        if s.is_protocol:
            continue
        _record_py_clone_and_method(p, s, clones, methods)
        if active:
            out.extend(_audit_py_symbol_limits(p, s, cfg))
    return out


def _audit_single_go_file(p: str, gf, cfg, in_scope, clones: dict[str, list[str]]) -> list[AuditFinding]:
    if gf.role == "GO_Test":
        return []
    active = bool(in_scope(p))
    out: list[AuditFinding] = []
    if active and gf.lines > cfg.max_file_lines_be:
        out.append(AuditFinding("warn", "OVERSIZED_FILE_GO", p, 1, f"Go file has {gf.lines} lines (limit {cfg.max_file_lines_be}); split responsibilities"))
    for s in gf.symbols:
        if s.norm_ast_hash:
            clones[f"go:{s.norm_ast_hash}"].append(f"{p}:{s.lineno}({s.name})")
        if active and s.complexity > cfg.max_fn_complexity:
            out.append(AuditFinding("warn", "HIGH_COMPLEXITY_GO", p, s.lineno, f"'{s.name}' has cyclomatic complexity {s.complexity} (limit {cfg.max_fn_complexity})"))
    return out


def _emit_clone_and_method_findings(clones: dict[str, list[str]], methods: dict[str, list[tuple[str, int]]], in_scope) -> list[AuditFinding]:
    out: list[AuditFinding] = []
    for locs in clones.values():
        if len(locs) > 1 and any(in_scope(loc.split(":")[0]) for loc in locs):
            f0, rest = locs[0].split(":", 1)
            out.append(AuditFinding("warn", "AST_STRUCTURAL_CLONE", f0, int(rest.split("(")[0]), f"Identical AST structure duplicated across {len(locs)} functions: {', '.join(locs)}"))
    for m_name, owners in methods.items():
        if len(owners) > 1 and any(in_scope(o[0].split("::")[0]) for o in owners):
            out.append(AuditFinding("info", "DUPLICATE_CONCRETE_METHOD", owners[0][0].split("::")[0], owners[0][1], f"Method '{m_name}' implemented in multiple concrete classes: {', '.join(o[0] for o in owners)}"))
    return out


def _check_env_and_i18n_hygiene(sg: RepoSupergraph, in_scope) -> list[AuditFinding]:
    ts_sub = [tf for p, tf in sg.ts_files.items() if in_scope(p)]
    py_sub = [pf for p, pf in sg.py_files.items() if in_scope(p)]
    go_sub = [gf for p, gf in sg.go_files.items() if in_scope(p)]
    env_info, i18n_info = audit_env_and_i18n(sg.cfg, ts_sub, py_sub, go_sub)
    out: list[AuditFinding] = []
    for ev in env_info["undocumented"]:
        f_path, ln_s = env_info["usages"][ev][0].split(" ")[0].split(":")
        out.append(AuditFinding("info", "UNDOCUMENTED_ENV_VAR", f_path, int(ln_s), f"ENV variable '{ev}' is read in code but missing from .env.example"))
    for mk in i18n_info["missing_in_master"]:
        out.append(AuditFinding("error", "MISSING_I18N_MASTER_KEY", sg.cfg.i18n_master_json or "i18n", 1, f"i18n key '{mk}' missing from master dictionary"))
    return out


def run_clean_code_audit(sg: RepoSupergraph, scope_paths: set[str] | None = None) -> list[AuditFinding]:
    in_scope = lambda p: scope_paths is None or p in scope_paths
    clones: dict[str, list[str]] = defaultdict(list)
    methods: dict[str, list[tuple[str, int]]] = defaultdict(list)

    findings = _check_syntax_and_cycles(sg, in_scope)
    findings.extend(_check_layer_boundaries(sg, in_scope))
    findings.extend(_check_rest_and_dto_drift(sg, in_scope))
    for p, tf in sorted(sg.ts_files.items()):
        findings.extend(_audit_single_ts_file(p, tf, sg.cfg, in_scope, clones))
    for p, pf in sorted(sg.py_files.items()):
        findings.extend(_audit_single_py_file(p, pf, sg.cfg, in_scope, clones, methods))
    for p, gf in sorted(sg.go_files.items()):
        findings.extend(_audit_single_go_file(p, gf, sg.cfg, in_scope, clones))
    findings.extend(_emit_clone_and_method_findings(clones, methods, in_scope))
    findings.extend(_check_env_and_i18n_hygiene(sg, in_scope))
    findings.extend(check_ts_senior_rules(sg, in_scope, AuditFinding))
    findings.extend(check_py_senior_rules(sg, in_scope, AuditFinding))
    findings.extend(check_go_senior_rules(sg, in_scope, AuditFinding))

    rank = {"error": 0, "warn": 1, "info": 2}
    return sorted(findings, key=lambda f: (rank.get(f.severity, 9), f.file, f.line, f.rule))
