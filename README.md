![Supergraph v6.0](./assets/banner.jpg)

# Supergraph v1.1c

**Deterministic Polyglot AST Cockpit, Graph MRI, Brick Engine & Hot-Graph MCP Server** for TypeScript/React, Python, Go, Rust, and Prisma/SQL repositories.

> Zero-AI static intelligence that gives both human engineers and AI models (Web Chat LLMs & MCP Agents) exact architectural vision, surgical context, and verified patching — in milliseconds.

---

## Why I Built Supergraph (The Story & Problems Solved)

When building complex full-stack products with AI coding agents (Claude Code, Cursor, Zed) and web-chat LLMs (Gemini, Claude, ChatGPT), the same five bottlenecks kept breaking velocity:

1. **Blind `grep` & Token Bloat:** AI agents burn 80% of their context window reading irrelevant files or guessing where a route, DTO, or UI component lives.
2. **Hallucinated Contracts & Props:** Models invent non-existent design-system props, drop Pydantic/TypeScript fields, or break upstream callers (`Ca` hubs) because they don't see the real dependency graph.
3. **Chat Context Decay:** After 15–20 messages in a web chat, the model forgets architectural invariants, ADR decisions, and earlier refactors — forcing painful restarts.
4. **Silent Production Bugs:** Syntax linters don't catch `Enum` state-machine drift between Backend and Frontend, HTTP calls inside DB transactions, `useEffect` race conditions, PII leaking into logs, or `osv-scanner` CVEs that are actually reachable in production.
5. **Monolith Creep & Risky Refactoring:** Files grow past 300+ lines with multiple disjoint responsibilities (`LCOM4 >= 2`), and splitting them manually risks breaking dozens of imports.

**Supergraph** was designed as a **single deterministic control plane** that parses the entire polyglot repository into a live dependency & call graph, orchestrates best-in-class Go/Rust binaries, and outputs compact, strictly validated XML dossiers (`4–65 KB`) tailored for both humans and LLMs.

---

## Quick Install (1 Command)

```bash
curl -fsSL https://raw.githubusercontent.com/soultech-pro/supergraph/main/install.sh | sh
```

Or install manually via `uv`:

```bash
uv tool install git+https://github.com/soultech-pro/supergraph.git
supergraph doctor --install
```

---

## How It Works Under the Hood

1. **Polyglot AST Layer:** Uses `tree-sitter` (TS/TSX/JS/Go), Python `ast`, and Rust/Prisma/SQL scanners with an incremental `AstDiskCache` and an in-memory **Hot-Graph RAM** engine (`~0.2–2 ms` cache hits for MCP & `watch`).
2. **Graph & Forensics Engine:** Builds a `NetworkX` directed graph enriched with REST contract linking (`FE SDK <-> BE Router`), async event topics (`publish <-> consumer`), Docker/Compose runtime topology, and Git history forensics.
3. **Go/Rust Signal Multiplication:** Orchestrates `osv-scanner` (intersected with real imports for **Reachable CVE**), `gitleaks`, `oxlint`/`biome`, `difftastic` (`difft`), `deadcode`, `d2`, `scc`, and `ast-grep`.
4. **Structured Artifacts (`.supergraph/`):** Every command prints a concise Rich cockpit summary (or `--compact` / `--json` for scripts) and saves strictly validated XML/D2/Mermaid files into:
   - `.supergraph/context/` — AI mission packets, briefs, specs, handoffs
   - `.supergraph/reports/` — MRI, security, bricks, infra, pipelines
   - `.supergraph/diagrams/` — Mermaid (`.mmd`) and D2 (`.d2`, `.svg`) maps
   - `.supergraph/diffs/` — semantic PR reviews, stacked diffs, monolith splits
   - `.supergraph/latest.<ext>` — always points to the most recent artifact

---

## Complete Feature & Command Reference

### 1. AI Context & Patching
| Command | What it does |
| :--- | :--- |
| `supergraph brief --role <mode> [target]` | Compiles **1 self-contained XML dossier** for web-chat AI (`architect`, `ui-ux`, `feature`, `qa`). |
| `supergraph pack --task "<desc>" -b 65` | **BM25 (FTS5) + Personalized PageRank** context packer: extracts only the most relevant functions, skeletons, invariants & `@adr(...)` decisions within a KB budget. |
| `supergraph spec <target> -c` | Brick Technical Passport: diagnosis, golden exemplar from your repo, `.d.ts`/DTO contracts & apply template. |
| `supergraph apply -c -d` | Transactional 3-tier fuzzy patcher (`<<<FILE / <<<SEARCH / === / >>>`) with `difft`/`delta` preview and atomic rollback. |
| `supergraph loop -c` | Closed-loop AI repair: runs `verify`; on failure, auto-builds a compact `repair_latest.xml` with only failing windows. |
| `supergraph handoff --note "..." -c` | Compact `4–10 KB` session relay packet to continue work in a fresh chat without losing invariants. |
| `supergraph search "<query>"` | Zero-AI SQLite FTS5 + Okapi BM25 semantic chunk search. |
| `supergraph delta` / `fix-pack` / `task-split` | Git progress delta, sniper traceback packer, and LCOM4 micro-task splitter. |

### 2. Architecture, Graph MRI & Brick Engine
| Command | What it does |
| :--- | :--- |
| `supergraph mri` | **Architecture MRI:** Compiler Dominator Trees (`nx.immediate_dominators` SPOFs), Betweenness Bridges, Louvain Community Alignment vs folders, and Robert C. Martin Main Sequence ($D = |A + I - 1|$). |
| `supergraph bricks` | Architectural Brick Radar: inventory by layer, missing bricks, hollow stubs & cracked monoliths (`LCOM4 >= 2`). |
| `supergraph split <file> --apply` | Automated AST Monolith Decomposer: extracts an isolated LCOM4 cluster + minimal imports into a submodule, leaves zero-breakage re-exports, and verifies with auto-rollback. |
| `supergraph scaffold <kind> <Name> -d <dom>` | Deterministically stamps vertical feature slices (`DTO + Repo + UseCase + Router + FE SDK + Screen + Tests + i18n`). |
| `supergraph harvest <owner/repo> [--atlas \| <Target>]` | **GitHub Brick Harvester:** shallow-clones a donor repo, ranks cleanest modules, and emits a **Transplant Passport** adapted to your local design system & exemplars. |
| `supergraph lego <unify\|move\|swap>` | Finds cross-domain duplicates (`unify`), moves modules while rewriting all caller imports (`move --apply`), or lists swappable `Protocol`/`interface` implementations (`swap`). |
| `supergraph model <Entity> [--strict]` | Entity Lifecycle X-Ray: DB/DTO schema, `Enum` **State Machine Drift** (`BE <-> FE`), and Meta Pysa PII/Taint alerts. |
| `supergraph blast <target> [--symbol <fn>]` | Google Kythe-style **symbolic blast radius** (filters out unrelated file-level importers). |
| `supergraph what-if <cut\|drop>` / `weight` | In-memory refactoring simulator (without touching disk) & transitive bundle/cold-start weight budget. |
| `supergraph adoption [pkg\|auto]` / `ledger` | Package/Design-System utilization (`.d.ts` props, shadow reinventions) & cross-stack entity ledger. |

### 3. Flows, Atlas, Events & Docker Infra
| Command | What it does |
| :--- | :--- |
| `supergraph journey <Screen\|Flow>` | **Happy Path + Sad Path Matrix:** Flow + backend `HTTPException` codes + UX triad + async events + Stripe reliability (`IO_INSIDE_DB_TX`, `Idempotency-Key`, `useEffect` race). |
| `supergraph flow <target> [--d2]` | End-to-end surgical function trace with Mermaid sequence & declarative D2 diagrams. |
| `supergraph atlas [--d2]` | Whole-app Process Atlas: maps all entrypoints, REST contracts, DB tables, and orphan screens/routes. |
| `supergraph events` | Async Event & Queue Linker (`publish`/`emit`/`send_task` <-> `consumer`/`subscribe`/`on`). |
| `supergraph infra [--d2 --strict]` | Docker & Compose Runtime Graph: 3-tier ENV parity (`Code <-> .env <-> Compose`) & Dockerfile production hardening. |
| `supergraph schema` | Scans Rust (`.rs`) modules and Prisma/SQL (`.prisma`, `.sql`) schemas into XML. |

### 4. Security, Contracts, UX & i18n
| Command | What it does |
| :--- | :--- |
| `supergraph sec [--strict]` | Polyglot AppSec: unprotected mutating routes, DTO secret leaks, SQLi, `shell=True`, XSS, CORS + **Reachable CVE** (`osv-scanner`) + `gitleaks` + Meta Pysa Taint/PII. |
| `supergraph contracts` / `boundaries --strict` | Bidirectional Request/Response DTO parity & DDD subdomain facade encapsulation audit. |
| `supergraph ux` / `i18n [--map \| --sync]` | WCAG 2.2 AA & Async State Triad (`loading/error/empty`) auditor + subdomain multilingual parity & auto-scaffolding. |
| `supergraph sql-audit` / `drift` | SQLAlchemy vs Alembic migration drift, unindexed FKs & architectural drift against `.supergraph-baseline.json`. |

### 5. Git, Pipelines, Watch & Maintenance
| Command | What it does |
| :--- | :--- |
| `supergraph pipe <quick\|release>` | Declarative command pipelines configured in `.supergraph.toml` (built-in `release`: `check -> sec -> boundaries -> infra -> preflight`). |
| `supergraph preflight [--strict]` | Flight-Readiness Gate (`GO_FOR_DEPLOY` / `NO_GO_BLOCKED`): verifies tests, drift, security, DDD, SQL, Dominator SPOF risk & declarative `[fitness]` contracts. |
| `supergraph review [base_ref]` | Google-Critique AST Semantic PR Reviewer: breaking symbols/DTOs/routes, CC spikes & impacted UI/tests. |
| `supergraph stack [--apply]` / `worktree` | Meta-style **Stacked Micro-Diffs** (bottom-up atomic layer commits) & isolated `git worktree` sandboxes. |
| `supergraph watch` | Live Hot-Graph terminal watcher: runs Clean Code + Pysa + Stripe + impacted tests on file save (~20ms). |
| `supergraph doctor [--install]` | Checks & auto-installs Go/Rust/Node companion binaries (`oxlint`, `biome`, `difft`, `gitleaks`, `osv-scanner`, `deadcode`, `d2`, `scc`, `gh`, `ast-grep`). |

---

## Working with AI Agents (MCP) vs. Web-Chat LLMs

### A. Autonomous Coding Agents (Claude Code, Cursor, Zed)
Supergraph includes a native **Model Context Protocol (MCP)** stdio server backed by an in-memory **Hot-Graph RAM** cache (`~0.2–2 ms` latency on unchanged files, incremental re-parse on edits).

Register it once:
```bash
claude mcp add supergraph -- ~/.local/bin/supergraph mcp
```

Agents immediately gain 30+ zero-hallucination tools (`sg_brief`, `sg_ctx`, `sg_flow`, `sg_model`, `sg_journey`, `sg_mri`, `sg_bricks`, `sg_harvest`, `sg_lego_unify`, `sg_infra`, `sg_review`, `sg_preflight`, `sg_what_if`, etc.).

### B. Web-Chat LLMs (Gemini, Claude, ChatGPT)
1. Paste [`CHAT_LLM_PROMPT.md`](./CHAT_LLM_PROMPT.md) into your System Prompt / Custom Instructions.
2. Generate a single compact dossier:
   ```bash
   supergraph brief --role architect          # or --role ui-ux / feature / qa
   supergraph pack --task "fix billing race"  # BM25 + Personalized PageRank
   ```
3. Attach the generated XML file from `.supergraph/` to the chat.
4. Copy the AI's surgical `<<<FILE / <<<SEARCH / === / >>>` response and apply + verify in one loop:
   ```bash
   supergraph apply -c -d && supergraph loop -c
   ```
5. When the chat gets long, run `supergraph handoff --note "next step" -c` and start a fresh chat with a 6 KB relay packet.

---

## License

AGPL-3.0 © [soultech-pro](https://github.com/soultech-pro)
