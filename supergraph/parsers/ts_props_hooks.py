from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class TsPropField:
    name: str
    type_str: str
    optional: bool
    is_callback: bool


@dataclass
class TsPropsInterface:
    name: str
    lineno: int
    fields: list[TsPropField] = field(default_factory=list)


@dataclass
class JsxBranchCandidate:
    lineno: int
    end_lineno: int
    lines: int
    root_tag: str
    captured_props: list[str] = field(default_factory=list)


def walk_ts(node):
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(reversed(cur.children))


def collect_ts_ids(node, src_bytes: bytes) -> list[str]:
    ids: set[str] = set()
    for sub in walk_ts(node):
        if sub.type in ("identifier", "type_identifier", "property_identifier"):
            ids.add(src_bytes[sub.start_byte:sub.end_byte].decode("utf-8", errors="ignore"))
    return sorted(ids)


def _is_fn_like_initializer(val_n, val_txt: str) -> bool:
    if val_n.type in ("arrow_function", "function_expression"):
        return True
    return val_txt.startswith(("useCallback(", "useMemo("))


def _extract_declarator_hook_item(decl, src_bytes: bytes, state_vars: list[str], sub_fns: list[tuple[str, int, int, list[str]]]) -> None:
    name_n = decl.child_by_field_name("name")
    val_n = decl.child_by_field_name("value")
    if not name_n or not val_n:
        return
    txt = lambda n: src_bytes[n.start_byte:n.end_byte].decode("utf-8", errors="ignore")
    val_txt = txt(val_n)
    if name_n.type == "array_pattern" and "useState" in val_txt:
        first_id = next((txt(c) for c in name_n.children if c.type == "identifier"), None)
        if first_id:
            state_vars.append(first_id)
    elif name_n.type == "identifier":
        nm = txt(name_n)
        if val_txt.startswith("useRef"):
            state_vars.append(nm)
        elif _is_fn_like_initializer(val_n, val_txt):
            sub_fns.append((nm, decl.start_point[0] + 1, decl.end_point[0] + 1, collect_ts_ids(val_n, src_bytes)))


def analyze_hook_internals(fn_node, src_bytes: bytes) -> tuple[list[str], list[tuple[str, int, int, list[str]]]]:
    state_vars: list[str] = []
    sub_fns: list[tuple[str, int, int, list[str]]] = []
    body = fn_node.child_by_field_name("body")
    if not body:
        return state_vars, sub_fns
    for stmt in body.children:
        if stmt.type == "lexical_declaration":
            for decl in stmt.children:
                if decl.type == "variable_declarator":
                    _extract_declarator_hook_item(decl, src_bytes, state_vars, sub_fns)
        elif stmt.type == "function_declaration":
            nm = stmt.child_by_field_name("name")
            if nm:
                fn_name = src_bytes[nm.start_byte:nm.end_byte].decode("utf-8", errors="ignore")
                sub_fns.append((fn_name, stmt.start_point[0] + 1, stmt.end_point[0] + 1, collect_ts_ids(stmt, src_bytes)))
    return state_vars, sub_fns


def parse_props_interface(node, src_bytes: bytes) -> TsPropsInterface | None:
    txt = lambda n: src_bytes[n.start_byte:n.end_byte].decode("utf-8", errors="ignore")
    name_n = node.child_by_field_name("name")
    body_n = node.child_by_field_name("body")
    if not name_n or not body_n:
        return None
    iname = txt(name_n)
    if not iname.endswith("Props"):
        return None
    fields: list[TsPropField] = []
    for ch in body_n.children:
        if ch.type not in ("property_signature", "method_signature"):
            continue
        fn_n = ch.child_by_field_name("name")
        if not fn_n:
            continue
        fname = txt(fn_n).strip("\x27\x22")
        raw_sig = txt(ch).strip().rstrip(";,")
        t_part = raw_sig.split(":", 1)[1].strip() if ":" in raw_sig else "() => void"
        fields.append(TsPropField(
            name=fname, type_str=t_part,
            optional=("?:" in raw_sig or f"{fname}?" in raw_sig),
            is_callback=("=>" in t_part or fname.startswith("on")),
        ))
    return TsPropsInterface(name=iname, lineno=node.start_point[0] + 1, fields=fields)


def extract_jsx_branch_candidates(ternary_node, prop_names: set[str], src_bytes: bytes) -> list[JsxBranchCandidate]:
    out: list[JsxBranchCandidate] = []
    for field_name in ("consequence", "alternative"):
        br = ternary_node.child_by_field_name(field_name)
        if not br:
            continue
        span = br.end_point[0] - br.start_point[0] + 1
        if span < 24:
            continue
        br_txt = src_bytes[br.start_byte:br.end_byte].decode("utf-8", errors="ignore")
        m_tag = re.search(r"<([A-Za-z][A-Za-z0-9_]*)", br_txt)
        if not m_tag:
            continue
        used = sorted(pn for pn in prop_names if re.search(rf"\b(?:p|props)\.{re.escape(pn)}\b|\b{re.escape(pn)}\b", br_txt))
        out.append(JsxBranchCandidate(lineno=br.start_point[0] + 1, end_lineno=br.end_point[0] + 1, lines=span, root_tag=m_tag.group(1), captured_props=used))
    return out


def count_prop_reads(src_text: str, prop_names: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for pn in prop_names:
        hits = len(re.findall(rf"\b(?:p|props)\.{re.escape(pn)}\b", src_text))
        if hits == 0:
            hits = max(0, len(re.findall(rf"\b{re.escape(pn)}\b", src_text)) - 2)
        counts[pn] = hits
    return counts
