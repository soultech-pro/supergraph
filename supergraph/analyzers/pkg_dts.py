from __future__ import annotations

import json
import pathlib
import re

DTS_PROPS_IFACE_RE = re.compile(r"export\s+interface\s+([A-Za-z_][A-Za-z0-9_]*Props)\s*\{([^}]{1,900})\}", re.MULTILINE)


def find_nm_pkg_dir(repo_root: pathlib.Path, pkg_name: str) -> pathlib.Path | None:
    if not pkg_name:
        return None
    for base in (repo_root / "apps/web/node_modules", repo_root / "node_modules"):
        cand = base / pkg_name
        if cand.is_dir():
            return cand
    return None


def read_npm_subpath_exports(repo_root: pathlib.Path, pkg_name: str) -> dict[str, list[str]]:
    pkg_dir = find_nm_pkg_dir(repo_root, pkg_name)
    pkg_json = (pkg_dir / "package.json") if pkg_dir else None
    if not pkg_json or not pkg_json.is_file():
        return {}
    try:
        exports = json.loads(pkg_json.read_text(encoding="utf-8")).get("exports", {})
    except ValueError:
        return {}
    if not isinstance(exports, dict):
        return {}
    subpaths = sorted(
        f"{pkg_name}/{k.lstrip('./')}" for k in exports
        if isinstance(k, str) and k.startswith("./") and not k.endswith(".css") and "*" not in k
    )
    return {pkg_name: subpaths}


def extract_ds_dts_signatures(repo_root: pathlib.Path, pkg_name: str, limit: int = 12) -> dict[str, str]:
    pkg_dir = find_nm_pkg_dir(repo_root, pkg_name)
    if not pkg_dir:
        return {}
    props_map: dict[str, str] = {}
    for dts in sorted(pkg_dir.rglob("*.d.ts"))[:35]:
        for m in DTS_PROPS_IFACE_RE.finditer(dts.read_text(encoding="utf-8", errors="ignore")):
            fields = [ln.strip().rstrip(";,") for ln in m.group(2).splitlines() if ":" in ln and not ln.strip().startswith(("//", "*"))]
            if fields:
                props_map[m.group(1)] = f"interface {m.group(1)} {{ {'; '.join(fields)[:260]} }}"
                if len(props_map) >= limit:
                    return props_map
    return props_map
