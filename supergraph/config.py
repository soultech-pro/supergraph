from __future__ import annotations

import os
import pathlib
import tomllib
from dataclasses import dataclass, field

DEFAULT_IGNORE_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "_audit_slices", ".next",
    "coverage", ".turbo", ".idea", ".vscode",
})
SOURCE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".go"})

UNIVERSAL_LAYER_RULES = [
    ("00-quarks", "01-atoms"), ("00-quarks", "02-molecules"), ("00-quarks", "03-organisms"),
    ("01-atoms", "02-molecules"), ("01-atoms", "03-organisms"), ("02-molecules", "03-organisms"),
    ("src/domain/", "src/infrastructure/"), ("src/domain/", "src/presentation/"),
    ("src/application/", "src/presentation/"),
]


@dataclass
class SupergraphConfig:
    root: pathlib.Path
    preset: str = "universal"
    ignore_dirs: set[str] = field(default_factory=lambda: set(DEFAULT_IGNORE_DIRS))
    max_file_lines_fe: int = 260
    max_file_lines_be: int = 380
    max_fn_complexity: int = 12
    max_fn_lines: int = 65
    max_fn_params: int = 6
    i18n_master_json: str | None = None
    design_system_pkg: str = ""
    barrel_files: set[str] = field(default_factory=set)
    api_barrels: set[str] = field(default_factory=lambda: {"api.ts", "apiClient.ts", "sdk.ts", "client.ts"})
    domain_roots: list[str] = field(default_factory=lambda: ["src/domains", "apps/web/src/domains", "apps/backend/src/domains", "domains"])
    i18n_dirs: list[str] = field(default_factory=lambda: ["locales", "src/locales", "apps/web/src/locales", "packages/shared-contracts/i18n"])
    public_routes: list[str] = field(default_factory=lambda: ["/v1/auth", "/auth", "/login", "/health", "/webhook", "/docs", "/openapi"])
    hex_token_map: dict[str, str] = field(default_factory=dict)
    fitness_max_distance: float = 1.0
    fitness_max_lcom4: int = 0
    fitness_forbid_cycles: bool = True
    fitness_require_tests_ca: int = 0
    layer_forbidden_rules: list[tuple[str, str]] = field(default_factory=lambda: list(UNIVERSAL_LAYER_RULES))

    def is_barrel_path(self, rel_path: str) -> bool:
        return any(rel_path.endswith(b) for b in self.barrel_files)

    def is_api_barrel_path(self, rel_path: str) -> bool:
        return any(rel_path.endswith(b) for b in self.api_barrels)

    @classmethod
    def load(cls, root: pathlib.Path) -> "SupergraphConfig":
        resolved = root.resolve()
        cfg = cls(root=resolved)
        _detect_default_i18n_and_preset(cfg, resolved)
        toml_path = resolved / ".supergraph.toml"
        if toml_path.is_file():
            _apply_toml_overrides(cfg, tomllib.loads(toml_path.read_text(encoding="utf-8")))
        return cfg


def _activate_astryx_preset(cfg: SupergraphConfig) -> None:
    cfg.preset = "astryx"
    cfg.design_system_pkg = "@astryxdesign/core"
    cfg.barrel_files.update({
        "apps/web/src/sdk/tarotApi.ts",
        "apps/web/src/sdk/types.ts",
        "apps/web/src/design-system/00-quarks/Q09_UiLocaleDict.ts",
    })
    cfg.api_barrels.add("tarotApi.ts")


def _detect_default_i18n_and_preset(cfg: SupergraphConfig, root: pathlib.Path) -> None:
    for cand in ("packages/shared-contracts/i18n/en.json", "apps/web/src/locales/en.json", "src/locales/en.json", "locales/en.json"):
        if (root / cand).is_file():
            cfg.i18n_master_json = cand
            break
    if (root / "apps/web/src/sdk/tarotApi.ts").is_file() or (root / "node_modules/@astryxdesign/core").is_dir():
        _activate_astryx_preset(cfg)


def _apply_project_section(cfg: SupergraphConfig, proj: dict) -> None:
    if proj.get("preset") == "astryx":
        _activate_astryx_preset(cfg)
    elif proj.get("preset") == "universal":
        cfg.preset = "universal"
    if "design_system_pkg" in proj:
        cfg.design_system_pkg = str(proj["design_system_pkg"])
    if "barrel_files" in proj:
        cfg.barrel_files = {str(x) for x in proj["barrel_files"]}
    if "api_barrels" in proj:
        cfg.api_barrels = {str(x) for x in proj["api_barrels"]}


def _apply_domain_sec_sections(cfg: SupergraphConfig, raw: dict) -> None:
    dom = raw.get("domains", {})
    if "roots" in dom:
        cfg.domain_roots = [str(x) for x in dom["roots"]]
    i18n = raw.get("i18n", {})
    if "dirs" in i18n:
        cfg.i18n_dirs = [str(x) for x in i18n["dirs"]]
    sec = raw.get("security", {})
    if "public_routes" in sec:
        cfg.public_routes = [str(x) for x in sec["public_routes"]]
    if isinstance(raw.get("tokens"), dict):
        cfg.hex_token_map = {str(k).lower(): str(v) for k, v in raw["tokens"].items()}


def _apply_fitness_section(cfg: SupergraphConfig, fit: dict) -> None:
    if "max_distance_main_seq" in fit:
        cfg.fitness_max_distance = float(fit["max_distance_main_seq"])
    if "max_lcom4_per_module" in fit:
        cfg.fitness_max_lcom4 = int(fit["max_lcom4_per_module"])
    if "forbid_new_cycles" in fit:
        cfg.fitness_forbid_cycles = bool(fit["forbid_new_cycles"])
    if "require_tests_for_ca_gte" in fit:
        cfg.fitness_require_tests_ca = int(fit["require_tests_for_ca_gte"])


def _apply_toml_overrides(cfg: SupergraphConfig, raw: dict) -> None:
    lim = raw.get("limits", {})
    cfg.max_file_lines_fe = int(lim.get("max_file_lines_fe", cfg.max_file_lines_fe))
    cfg.max_file_lines_be = int(lim.get("max_file_lines_be", cfg.max_file_lines_be))
    cfg.max_fn_complexity = int(lim.get("max_fn_complexity", cfg.max_fn_complexity))
    cfg.max_fn_lines = int(lim.get("max_fn_lines", cfg.max_fn_lines))
    cfg.max_fn_params = int(lim.get("max_fn_params", cfg.max_fn_params))
    if "ignore_dirs" in raw:
        cfg.ignore_dirs.update(raw["ignore_dirs"])
    if "i18n_master" in raw:
        cfg.i18n_master_json = str(raw["i18n_master"])
    if "forbidden_layers" in raw:
        cfg.layer_forbidden_rules = [(str(a), str(b)) for a, b in raw["forbidden_layers"]]
    _apply_project_section(cfg, raw.get("project", {}))
    _apply_domain_sec_sections(cfg, raw)
    _apply_fitness_section(cfg, raw.get('fitness', {}))


def iter_repo_files(cfg: SupergraphConfig) -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(cfg.root, topdown=True):
        dirnames[:] = sorted(d for d in dirnames if d not in cfg.ignore_dirs and not d.startswith("."))
        base = pathlib.Path(dirpath)
        for fname in sorted(filenames):
            if not fname.endswith(".d.ts") and os.path.splitext(fname)[1] in SOURCE_EXTS:
                out.append(base / fname)
    return out
