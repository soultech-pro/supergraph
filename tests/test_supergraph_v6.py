from __future__ import annotations

import pathlib

from supergraph.analyzers.watcher import run_watch_tick
from supergraph.parsers.rust_prisma_parser import run_rust_and_schema_scan


def test_watch_tick_and_rust_prisma_scanner(tmp_path: pathlib.Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "prisma").mkdir()
    (tmp_path / "src/app.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    (tmp_path / "src/lib.rs").write_text("use std::io;\npub struct Engine {}\npub fn start() {}\n", encoding="utf-8")
    (tmp_path / "prisma/schema.prisma").write_text("model Order {\n  id String @id\n  status String\n}\n", encoding="utf-8")

    w_xml, _ = run_watch_tick(tmp_path, changed_paths={"src/app.py"})
    assert 'total_alerts="0"' in w_xml

    s_xml, _ = run_rust_and_schema_scan(tmp_path)
    assert 'rust_files="1"' in s_xml and 'schema_models="1"' in s_xml and 'name="Order"' in s_xml
