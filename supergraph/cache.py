from __future__ import annotations

import hashlib
import pathlib
import pickle
from typing import Any

CACHE_SCHEMA_VERSION = "2.1.0"
CACHE_DIR = pathlib.Path.home() / ".cache" / "supergraph"


class AstDiskCache:
    def __init__(self, repo_root: pathlib.Path) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        repo_hash = hashlib.sha1(str(repo_root.resolve()).encode("utf-8")).hexdigest()[:14]
        self._path = CACHE_DIR / f"ast_{repo_hash}.pkl"
        self._entries: dict[str, tuple[int, int, Any]] = {}
        self._dirty = False
        if self._path.is_file():
            try:
                raw = pickle.loads(self._path.read_bytes())
                if isinstance(raw, dict) and raw.get("version") == CACHE_SCHEMA_VERSION:
                    self._entries = raw.get("entries", {})
            except Exception:
                self._entries = {}

    def get(self, rel_path: str, mtime_ns: int, size: int) -> Any | None:
        hit = self._entries.get(rel_path)
        if hit and hit[0] == mtime_ns and hit[1] == size:
            return hit[2]
        return None

    def put(self, rel_path: str, mtime_ns: int, size: int, data: Any) -> None:
        self._entries[rel_path] = (mtime_ns, size, data)
        self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            payload = {"version": CACHE_SCHEMA_VERSION, "entries": self._entries}
            self._path.write_bytes(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))
            self._dirty = False
        except OSError:
            return


def init_sqlite_schema(conn: Any, ddl: str) -> None:
    conn.executescript(ddl)
