from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from supergraph.cache import init_sqlite_schema

CACHE_DIR = pathlib.Path.home() / ".cache" / "supergraph"


@dataclass
class ScipSyncResult:
    ok: bool
    indexer: str
    index_path: pathlib.Path | None
    message: str


def find_scip_index(repo_root: pathlib.Path) -> pathlib.Path | None:
    for rel in (".supergraph/index.scip", "index.scip"):
        cand = repo_root / rel
        if cand.is_file():
            return cand
    return None


def _scip_db_path(repo_root: pathlib.Path) -> pathlib.Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(str(repo_root.resolve()).encode("utf-8")).hexdigest()[:14]
    return CACHE_DIR / f"scip_{h}.sqlite"


_SCIP_DDL = """
CREATE TABLE IF NOT EXISTS scip_meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS scip_occ (
    symbol TEXT, short_name TEXT, file TEXT, line INTEGER, is_def INTEGER
);
CREATE INDEX IF NOT EXISTS idx_scip_short ON scip_occ(short_name);
"""


def _ingest_scip_json(conn: sqlite3.Connection, data: dict, sig: str) -> None:
    conn.execute("DELETE FROM scip_occ")
    rows: list[tuple[str, str, str, int, int]] = []
    for doc in data.get("documents", []):
        rel_p = str(doc.get("relative_path", ""))
        for occ in doc.get("occurrences", []):
            sym = str(occ.get("symbol", ""))
            if not sym or sym.startswith("local "):
                continue
            rng = occ.get("range", [0])
            line_no = int(rng[0]) + 1 if rng else 1
            roles = int(occ.get("symbol_roles", 0))
            is_def = 1 if (roles & 1) else 0
            short = sym.rstrip(".#()").split("/")[-1].split(".")[-1].split("#")[-1]
            rows.append((sym, short, rel_p, line_no, is_def))
    conn.executemany("INSERT INTO scip_occ VALUES (?, ?, ?, ?, ?)", rows)
    conn.execute("INSERT OR REPLACE INTO scip_meta VALUES ('sig', ?)", (sig,))
    conn.commit()


def _ensure_scip_sqlite(repo_root: pathlib.Path, scip_file: pathlib.Path) -> sqlite3.Connection | None:
    scip_cli = shutil.which("scip")
    if not scip_cli:
        return None
    st = scip_file.stat()
    sig = f"{st.st_mtime_ns}:{st.st_size}"
    conn = sqlite3.connect(_scip_db_path(repo_root))
    init_sqlite_schema(conn, _SCIP_DDL)
    cur = conn.execute("SELECT v FROM scip_meta WHERE k='sig'").fetchone()
    if cur and cur[0] == sig:
        return conn
    res = subprocess.run([scip_cli, "print", "--json", str(scip_file)], cwd=repo_root, capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        conn.close()
        return None
    try:
        _ingest_scip_json(conn, json.loads(res.stdout), sig)
        return conn
    except Exception:
        conn.close()
        return None


def query_scip_symbol(repo_root: pathlib.Path, name: str) -> tuple[bool, list[str], list[str]]:
    """Return (scip_active, definitions, references) from cached index.scip if available."""
    scip_file = find_scip_index(repo_root)
    if not scip_file:
        return False, [], []
    conn = _ensure_scip_sqlite(repo_root, scip_file)
    if conn is None:
        return False, [], []
    rows = conn.execute(
        "SELECT file, line, is_def, symbol FROM scip_occ WHERE short_name = ? LIMIT 80",
        (name,),
    ).fetchall()
    conn.close()
    defs = sorted({f"{r[0]}:{r[1]} [SCIP]" for r in rows if r[2] == 1})
    refs = sorted({f"{r[0]}:{r[1]} [SCIP]" for r in rows if r[2] == 0})
    return True, defs, refs


def _detect_indexer_cmd(repo_root: pathlib.Path, out_file: pathlib.Path) -> tuple[str, list[str], pathlib.Path, str]:
    if (repo_root / "go.mod").is_file():
        return "scip-go", ["scip-go", "--output", str(out_file)], repo_root, "go install github.com/scip-code/scip-go/cmd/scip-go@latest"
    if (repo_root / "apps/web/tsconfig.json").is_file():
        return "scip-typescript", ["scip-typescript", "index", "--output", str(out_file)], repo_root / "apps/web", "npm i -g @sourcegraph/scip-typescript"
    if (repo_root / "tsconfig.json").is_file():
        return "scip-typescript", ["scip-typescript", "index", "--output", str(out_file)], repo_root, "npm i -g @sourcegraph/scip-typescript"
    return "scip-python", ["scip-python", "index", "--output", str(out_file)], repo_root, "npm i -g @sourcegraph/scip-python"


def sync_scip_index(repo_root: pathlib.Path) -> ScipSyncResult:
    """Detect project stack and run installed SCIP compiler indexer into .supergraph/index.scip."""
    ws = repo_root / ".supergraph"
    ws.mkdir(parents=True, exist_ok=True)
    out_file = ws / "index.scip"
    name, cmd, work_dir, install_hint = _detect_indexer_cmd(repo_root, out_file)
    if not shutil.which(name):
        return ScipSyncResult(False, name, None, f"Indexer '{name}' not installed. Install with: {install_hint}")
    res = subprocess.run(cmd, cwd=work_dir, capture_output=True, text=True)
    if res.returncode != 0 or not out_file.is_file():
        return ScipSyncResult(False, name, None, (res.stdout + res.stderr).strip()[:300])
    return ScipSyncResult(True, name, out_file, f"SCIP index synced to {out_file.relative_to(repo_root)}")
