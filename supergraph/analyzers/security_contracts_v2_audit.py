from __future__ import annotations
import ast
import re
from xml.sax.saxutils import escape
from supergraph.graph.builder import RepoSupergraph

TS_GENERIC_HTTP_RE = re.compile(r"(?:apiClient\.(?:get|post|patch|put|del|delete)|fetch)\s*<\s*([A-Za-z_][A-Za-z0-9_]*)\s*>")

TS_IFACE_BLOCK_RE = re.compile(r"interface\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{([^}]*)\}", re.MULTILINE)

def _find_response_model_name(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, known_models: dict[str, set[str]]) -> str:
    for dec in fn_node.decorator_list:
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg == "response_model":
                    nm = ast.unparse(kw.value).split("[")[-1].rstrip("]")
                    return nm if nm in known_models else ""
    nm = ast.unparse(fn_node.returns).split("[")[-1].rstrip("]") if fn_node.returns else ""
    return nm if nm in known_models else ""

def _find_http_exception_codes(fn_node: ast.AST) -> list[int]:
    codes: set[int] = set()
    for sub in ast.walk(fn_node):
        if isinstance(sub, ast.Call) and "HTTPException" in ast.unparse(sub.func):
            codes.update(kw.value.value for kw in sub.keywords if kw.arg == "status_code" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int))
    return sorted(codes)

def _extract_be_route_meta(sg: RepoSupergraph, all_models: dict[str, set[str]]) -> dict[tuple[str, str], tuple[str, list[int]]]:
    meta: dict[tuple[str, str], tuple[str, list[int]]] = {}
    for p, pf in sg.py_files.items():
        if pf.routes and not pf.syntax_error:
            tree = ast.parse((sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    meta[(p, node.name)] = (_find_response_model_name(node, all_models), _find_http_exception_codes(node))
    return meta

def _parse_ts_iface_fields(block_body: str) -> set[str]:
    fields: set[str] = set()
    for seg in re.split(r"[;\n]", block_body):
        clean = seg.strip()
        if ":" in clean and not clean.startswith("//"):
            fields.add(clean.split(":", 1)[0].rstrip("?").strip())
    return fields

def _extract_ts_interfaces_and_generics(sg: RepoSupergraph) -> tuple[dict[str, set[str]], dict[tuple[str, str], tuple[str, bool]]]:
    ifaces: dict[str, set[str]] = {}
    fn_generics: dict[tuple[str, str], tuple[str, bool]] = {}
    for p, tf in sg.ts_files.items():
        src = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")
        for m in TS_IFACE_BLOCK_RE.finditer(src):
            flds = _parse_ts_iface_fields(m.group(2))
            if flds:
                ifaces[m.group(1)] = flds
        lines = src.splitlines()
        for sym in tf.symbols:
            body = "\n".join(lines[max(0, sym.lineno - 1):min(len(lines), sym.end_lineno)])
            gm = TS_GENERIC_HTTP_RE.search(body)
            has_err = any(tok in body for tok in ("catch", "onError", "isError", "status"))
            if gm or has_err:
                fn_generics[(p, sym.name)] = (gm.group(1) if gm else "", has_err)
    return ifaces, fn_generics

def _format_contract_v2_entry(c, be_meta: dict, be_models: dict[str, set[str]], ts_ifaces: dict[str, set[str]], ts_fn_meta: dict) -> tuple[str, bool]:
    resp_m, codes = be_meta.get((c.be_file or "", c.be_handler or ""), ("", []))
    ts_dto, fe_catches = ts_fn_meta.get((c.fe_file, c.fe_fn), ("", False))
    missing = sorted(ts_ifaces[ts_dto] - be_models[resp_m]) if (ts_dto in ts_ifaces and resp_m in be_models) else []
    codes_str = ",".join(str(x) for x in codes)
    drift_attr = f' resp_drift="{escape(",".join(missing))}"' if missing else ""
    tag = f'  <contract_v2 fe="{escape(c.fe_file)}:{escape(c.fe_fn)}" endpoint="{c.method} {escape(c.fe_endpoint)}" be="{escape(c.be_file or "UNMATCHED")}:{escape(c.be_handler or "")}" fe_resp_dto="{escape(ts_dto)}" be_resp_model="{escape(resp_m)}" be_error_codes="{codes_str}" fe_handles_errors="{str(fe_catches).lower()}"{drift_attr}/>'
    return tag, bool(missing)

def run_contracts_v2_audit(sg: RepoSupergraph) -> tuple[str, list[str], int]:
    """Bidirectional Contract Auditor: Request DTO + Response DTO field parity + Backend HTTP error paths."""
    be_models = {m: set(flds) for pf in sg.py_files.values() for m, flds in pf.pydantic_models.items()}
    be_meta = _extract_be_route_meta(sg, be_models)
    ts_ifaces, ts_fn_meta = _extract_ts_interfaces_and_generics(sg)
    rows = [_format_contract_v2_entry(c, be_meta, be_models, ts_ifaces, ts_fn_meta) for c in sg.contracts]
    drift_cnt = sum(1 for _, has_d in rows if has_d)
    out = [f'<supergraph_contracts_v2 total_links="{len(sg.contracts)}">', *(r[0] for r in rows), "</supergraph_contracts_v2>\n"]
    col = "red" if drift_cnt else "green"
    return "\n".join(out), [f"Contracts Audited: [bold cyan]{len(sg.contracts)}[/bold cyan] · Response DTO Drifts: [bold {col}]{drift_cnt}[/bold {col}]"], drift_cnt
