from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

SG_BIN_DIR = pathlib.Path(sys.executable).parent


def _resolve_ast_grep_bin() -> str | None:
    venv_bin = SG_BIN_DIR / "ast-grep"
    if venv_bin.is_file():
        return str(venv_bin)
    return shutil.which("ast-grep")


def _build_codemod_args(bin_path: str, lang: str, pattern: str, rewrite: str | None, target_path: str, apply: bool) -> list[str]:
    cmd = [bin_path, "run", "--lang", lang, "--pattern", pattern]
    if rewrite is not None:
        cmd.extend(["--rewrite", rewrite])
        if apply:
            cmd.append("--update-all")
    if not apply:
        cmd.append("--json=compact")
    cmd.append(target_path)
    return cmd


def run_ast_codemod(repo_root: pathlib.Path, lang: str, pattern: str, rewrite: str | None = None, subpath: str = ".", apply: bool = False) -> str:
    bin_path = _resolve_ast_grep_bin()
    if not bin_path:
        return '<supergraph_codemod error="ast-grep binary not found"/>\n'

    cmd = _build_codemod_args(bin_path, lang, pattern, rewrite, subpath, apply)
    res = subprocess.run(cmd, cwd=repo_root, capture_output=True, text=True)
    if apply:
        msg = (res.stdout + res.stderr).strip() or "Applied AST rewrite cleanly."
        return f'<supergraph_codemod applied="true" lang="{escape(lang)}" exit_code="{res.returncode}"><![CDATA[\n{msg}\n]]></supergraph_codemod>\n'

    try:
        matches = json.loads(res.stdout) if res.stdout.strip() else []
    except json.JSONDecodeError:
        matches = []

    out = [f'<supergraph_codemod applied="false" lang="{escape(lang)}" matches="{len(matches)}">']
    for m in matches[:60]:
        f_rel = str(m.get("file", ""))
        ln = m.get("range", {}).get("start", {}).get("line", 0) + 1
        snippet = str(m.get("text", "")).strip()
        repl = str(m.get("replacement", ""))
        repl_attr = f' replacement="{escape(repl)}"' if repl else ""
        out.append(f'  <match file="{escape(f_rel)}" line="{ln}"{repl_attr}>{escape(snippet)}</match>')
    out.append("</supergraph_codemod>\n")
    return "\n".join(out)

CODEMOD_RECIPES: dict[str, tuple[str, str, str | None, str]] = {
    "ts-no-console": ("tsx", "console.log($$$ARGS)", "", "Find/strip leftover console.log statements"),
    "py-no-print": ("py", "print($$$ARGS)", None, "Audit raw print() calls in backend modules"),
    "py-dict-get": ("py", "$D[$K] if $K in $D else $DEF", "$D.get($K, $DEF)", "Simplify verbose dict membership ternary to .get()"),
    "go-fmt-errorf": ("go", "errors.New(fmt.Sprintf($FMT, $$$ARGS))", "fmt.Errorf($FMT, $$$ARGS)", "Idiomatic fmt.Errorf instead of errors.New(fmt.Sprintf)"),
}


def run_named_recipe(repo_root: pathlib.Path, recipe_name: str, subpath: str = ".", apply: bool = False) -> str:
    if recipe_name not in CODEMOD_RECIPES:
        avail = ", ".join(sorted(CODEMOD_RECIPES))
        return f'<supergraph_codemod error="Unknown recipe: {escape(recipe_name)}" available="{escape(avail)}"/>\n'
    lang, pat, rew, _ = CODEMOD_RECIPES[recipe_name]
    return run_ast_codemod(repo_root, lang=lang, pattern=pat, rewrite=rew, subpath=subpath, apply=apply)
