from __future__ import annotations

import pathlib
import stat

MARKER_START = "# >>> supergraph-hook"
MARKER_END = "# <<< supergraph-hook"


def _strip_existing_block(content: str) -> str:
    if MARKER_START not in content or MARKER_END not in content:
        return content
    before = content.split(MARKER_START, 1)[0].rstrip("\n")
    after = content.split(MARKER_END, 1)[1].lstrip("\n")
    parts = [p for p in (before, after) if p]
    return "\n\n".join(parts) + ("\n" if parts else "")


def _build_hook_block(profile: str) -> str:
    flags = "--ratchet --strict" if profile == "ratchet" else "--strict"
    return (
        f"{MARKER_START}\n"
        'if [ "${SUPERGRAPH_SKIP:-0}" != "1" ]; then\n'
        '  export PATH="$HOME/.local/bin:$PATH"\n'
        "  if command -v supergraph >/dev/null 2>&1; then\n"
        f"    supergraph gate {flags} --raw >/dev/null || {{\n"
        '      echo "[supergraph] Pre-commit gate blocked commit. Run `supergraph fix-pack` or bypass with SUPERGRAPH_SKIP=1."\n'
        "      exit 1\n"
        "    }\n"
        "  fi\n"
        "fi\n"
        f"{MARKER_END}\n"
    )


def install_pre_commit_hook(repo_root: pathlib.Path, profile: str = "ratchet", uninstall: bool = False) -> tuple[pathlib.Path, str]:
    git_dir = repo_root / ".git"
    if not git_dir.is_dir():
        raise FileNotFoundError(f"Not a git repository: {repo_root}")

    hooks_dir = git_dir / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    existing = hook_path.read_text(encoding="utf-8") if hook_path.is_file() else "#!/usr/bin/env sh\nset -e\n"
    cleaned = _strip_existing_block(existing)

    if uninstall:
        hook_path.write_text(cleaned or "#!/usr/bin/env sh\n", encoding="utf-8")
        return hook_path, "uninstalled"

    sep = "\n" if cleaned and not cleaned.endswith("\n") else ""
    hook_path.write_text(cleaned + sep + _build_hook_block(profile), encoding="utf-8")
    hook_path.chmod(hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hook_path, f"installed (profile={profile})"
