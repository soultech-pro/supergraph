from __future__ import annotations

import hashlib
import pathlib
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from xml.sax.saxutils import escape

from supergraph.cache import init_sqlite_schema
from supergraph.graph.builder import RepoSupergraph

INDEX_SCHEMA = "2.0.0"
CACHE_DIR = pathlib.Path.home() / ".cache" / "supergraph"
_IDENT_SPLIT_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+")
_MUTATION_RE = re.compile(
    r"\b(self\.[a-zA-Z0-9_]+\s*=|session\.(?:add|delete|execute)|s\.(?:add|execute)|"
    r"localStorage\.setItem|sessionStorage\.setItem|window\.location\.hash\s*=|"
    r"set[A-Z][a-zA-Z0-9_]*\(|\.setState\()"
)


@dataclass
class EvidenceChunk:
    file: str
    symbol: str
    kind: str
    role: str
    start_line: int
    end_line: int
    doc_summary: str
    mutates: str
    score: float
    snippet: str


def _git_head_rev(root: pathlib.Path) -> str:
    res = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else "working-tree"


def _expand_identifiers(text: str) -> str:
    words: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+", text):
        words.append(raw.lower())
        for part in raw.split("_"):
            words.extend(m.group(0).lower() for m in _IDENT_SPLIT_RE.finditer(part))
    return " ".join(words)


_PY_DOC_RE = re.compile(r'"{3}([^"]+)"{3}|\x27{3}([^\x27]+)\x27{3}')
_JSDOC_RE = re.compile(r"/\*\*([^*]|\*(?!/))*\*/")
_CLEAN_LINE_COMMENT_RE = re.compile(r"^\s*(?://|#)\s*([A-Za-zА-Яа-я0-9].{5,115})$")


def _extract_clean_doc(lines: list[str], start_l: int, end_l: int) -> str:
    body_head = "\n".join(lines[max(0, start_l - 1):min(len(lines), min(end_l, start_l + 6))])
    py_m = _PY_DOC_RE.search(body_head)
    if py_m:
        first_line = (py_m.group(1) or py_m.group(2) or "").strip().splitlines()[0].strip()
        if len(first_line) >= 6:
            return first_line[:120]

    pre_window = "\n".join(lines[max(0, start_l - 6):max(0, start_l - 1)])
    js_m = _JSDOC_RE.search(pre_window)
    if js_m:
        cleaned = re.sub(r"^\s*\*\s?", "", js_m.group(0)[3:-2].strip(), flags=re.MULTILINE).splitlines()
        if cleaned and len(cleaned[0].strip()) >= 6:
            return cleaned[0].strip()[:120]

    for ln in reversed(lines[max(0, start_l - 3):max(0, start_l - 1)]):
        cm = _CLEAN_LINE_COMMENT_RE.match(ln)
        if cm and not cm.group(1).startswith("--"):
            return cm.group(1).strip()[:120]
    return ""


def _extract_doc_and_mutations(lines: list[str], start_l: int, end_l: int) -> tuple[str, str]:
    doc = _extract_clean_doc(lines, start_l, end_l)
    body_txt = "\n".join(lines[max(0, start_l - 1):min(len(lines), end_l)])
    muts = sorted({m.group(1).replace("=", "").replace("(", "").strip() for m in _MUTATION_RE.finditer(body_txt)})
    return doc, ", ".join(muts[:6])


def _iter_repo_chunks(sg: RepoSupergraph):
    for p, tf in sg.ts_files.items():
        if tf.role == "FE_Test":
            continue
        lines = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines()
        imps = " ".join(tf.design_system_pkgs + list(tf.named_imports.keys()))
        for s in tf.symbols:
            doc, muts = _extract_doc_and_mutations(lines, s.lineno, s.end_lineno)
            body = "\n".join(lines[max(0, s.lineno - 1):min(len(lines), s.end_lineno)])
            yield p, s.name, s.kind, tf.role, s.lineno, s.end_lineno, doc, muts, imps, body

    for p, pf in sg.py_files.items():
        if pf.role == "BE_Test":
            continue
        lines = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines()
        imps = " ".join(pf.resolved_deps + pf.db_tables)
        for s in pf.symbols:
            if s.is_protocol:
                continue
            doc, muts = _extract_doc_and_mutations(lines, s.lineno, s.end_lineno)
            body = "\n".join(lines[max(0, s.lineno - 1):min(len(lines), s.end_lineno)])
            yield p, s.name, s.kind, pf.role, s.lineno, s.end_lineno, doc, muts, imps, body
    for p, gf in sg.go_files.items():
        if gf.role == "GO_Test":
            continue
        lines = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore").splitlines()
        imps = " ".join(gf.resolved_deps)
        for s in gf.symbols:
            doc, muts = _extract_doc_and_mutations(lines, s.lineno, s.end_lineno)
            body = "\n".join(lines[max(0, s.lineno - 1):min(len(lines), s.end_lineno)])
            yield p, s.name, s.kind, gf.role, s.lineno, s.end_lineno, doc, muts, imps, body


_FTS_DDL = """
CREATE TABLE IF NOT EXISTS index_meta (k TEXT PRIMARY KEY, v TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS code_chunks_fts USING fts5(
    file, symbol, kind, role, start_line UNINDEXED, end_line UNINDEXED,
    doc_summary, mutates, provenance_tokens, raw_snippet UNINDEXED,
    tokenize='unicode61'
);
"""


def _rebuild_fts_index(conn: sqlite3.Connection, sg: RepoSupergraph, rev: str, fingerprint: str) -> None:
    conn.execute("DELETE FROM code_chunks_fts")
    rows = []
    for f_path, sym, kind, role, l0, l1, doc, muts, imps, body in _iter_repo_chunks(sg):
        prov = _expand_identifiers(f"{f_path} {sym} {role} {doc} {muts} {imps} {body[:1600]}")
        snippet = "\n".join(body.splitlines()[:18])
        rows.append((f_path, sym, kind, role, str(l0), str(l1), doc, muts, prov, snippet))
    conn.executemany("INSERT INTO code_chunks_fts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('fingerprint', ?)", (fingerprint,))
    conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('git_rev', ?)", (rev,))
    conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('schema', ?)", (INDEX_SCHEMA,))
    conn.commit()


def _ensure_fresh_fts_db(sg: RepoSupergraph) -> tuple[sqlite3.Connection, str]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    repo_id = hashlib.sha1(str(sg.cfg.root).encode("utf-8")).hexdigest()[:14]
    db_path = CACHE_DIR / f"fts5_{repo_id}.sqlite"
    conn = sqlite3.connect(db_path)
    init_sqlite_schema(conn, _FTS_DDL)

    rev = _git_head_rev(sg.cfg.root)
    fp_raw = f"{INDEX_SCHEMA}|{rev}|{len(sg.ts_files)}|{len(sg.py_files)}|{len(sg.go_files)}|{sg.digraph.number_of_edges()}"
    fp = hashlib.sha1(fp_raw.encode("utf-8")).hexdigest()[:16]

    cur_fp = conn.execute("SELECT v FROM index_meta WHERE k='fingerprint'").fetchone()
    if not cur_fp or cur_fp[0] != fp:
        _rebuild_fts_index(conn, sg, rev, fp)
    return conn, rev


def _build_fts_match_expr(query: str) -> str:
    terms = [t for t in _expand_identifiers(query).split() if len(t) >= 2]
    unique_terms = list(dict.fromkeys(terms))[:10]
    return " OR ".join(f'"{t}"*' for t in unique_terms)


def search_contextual_bm25(sg: RepoSupergraph, query: str, limit: int = 10) -> tuple[str, list[EvidenceChunk]]:
    conn, rev = _ensure_fresh_fts_db(sg)
    match_expr = _build_fts_match_expr(query)
    if not match_expr:
        conn.close()
        return rev, []

    sql = """
        SELECT file, symbol, kind, role, start_line, end_line, doc_summary, mutates,
               bm25(code_chunks_fts, 2.0, 5.0, 1.0, 1.5, 3.0, 2.5, 1.2) AS rank_score,
               raw_snippet
        FROM code_chunks_fts
        WHERE code_chunks_fts MATCH ?
        ORDER BY rank_score ASC
        LIMIT ?
    """
    rows = conn.execute(sql, (match_expr, limit)).fetchall()
    conn.close()

    hits = [
        EvidenceChunk(
            file=r[0], symbol=r[1], kind=r[2], role=r[3],
            start_line=int(r[4]), end_line=int(r[5]),
            doc_summary=r[6], mutates=r[7],
            score=round(abs(float(r[8])), 3), snippet=r[9],
        )
        for r in rows
    ]
    return rev, hits


def emit_search_evidence_xml(query: str, rev: str, hits: list[EvidenceChunk]) -> str:
    out = [f'<supergraph_evidence_packet query="{escape(query)}" git_rev="{escape(rev)}" index_engine="sqlite_fts5_bm25" hits="{len(hits)}">']
    for h in hits:
        mut_attr = f' mutates="{escape(h.mutates)}"' if h.mutates else ""
        doc_attr = f' doc="{escape(h.doc_summary)}"' if h.doc_summary else ""
        safe_snip = h.snippet.replace("]]>", "]]]]><![CDATA[>")
        out.append(
            f'  <chunk file="{escape(h.file)}" symbol="{escape(h.symbol)}" kind="{h.kind}" role="{h.role}" '
            f'lines="{h.start_line}-{h.end_line}" bm25_score="{h.score}"{mut_attr}{doc_attr}><![CDATA[\n{safe_snip}\n]]></chunk>'
        )
    out.append("</supergraph_evidence_packet>\n")
    return "\n".join(out)
