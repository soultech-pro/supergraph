from __future__ import annotations
from xml.sax.saxutils import escape
from supergraph.analyzers.ai_scaffolding import number_lines, read_package_exports
from supergraph.graph.builder import RepoSupergraph

def _cdata(text: str) -> str:
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[\n{safe}\n]]>"

def build_blueprint_xml(sg: RepoSupergraph, role_query: str, max_examples: int = 2) -> tuple[str, list[str]]:
    """Pick the cleanest existing files of a given architectural role + DS exports as a generation template."""
    q = role_query.lower()
    cands = [
        (p, sg.digraph.nodes[p].get("lines", 999))
        for p in sg.digraph.nodes()
        if q in sg.digraph.nodes[p].get("role", "").lower() and "index." not in p
    ]
    cands.sort(key=lambda x: abs(x[1] - 90))
    chosen = [p for p, _ in cands[:max_examples]]
    ds_pkg = sg.cfg.design_system_pkg
    ds_exp = read_package_exports(sg.cfg.root, ds_pkg).get(ds_pkg, [])

    out = [f'<supergraph_blueprint role="{escape(role_query)}" examples="{len(chosen)}">']
    out.append("  <ai_instructions>Use these reference files as exact structural/import templates. Follow the listed valid_ds_subpaths strictly.</ai_instructions>")
    if ds_exp:
        out.append(f'  <valid_ds_subpaths pkg="{escape(ds_pkg)}">{escape(", ".join(ds_exp))}</valid_ds_subpaths>')
    for p in chosen:
        src = (sg.cfg.root / p).read_text(encoding="utf-8", errors="ignore")
        out.append(f'  <reference_file path="{escape(p)}" role="{sg.digraph.nodes[p].get("role", "")}">{_cdata(number_lines(src))}</reference_file>')
    out.append("</supergraph_blueprint>\n")
    return "\n".join(out), [f"Role: [bold cyan]{role_query}[/bold cyan] · Reference Templates: [bold green]{', '.join(chosen) or 'None'}[/bold green]"]
