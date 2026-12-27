# Supergraph v5.0 — AI Agent & Architectural Orchestration Protocol

`supergraph` (`~/.local/bin/supergraph`) is a deterministic, zero-AI polyglot AST Cockpit (TS/React/Astryx, Python, Go), Graph MRI, Go/Rust tool orchestrator, Docker/Git engine, Brick Harvester/Lego platform, and Hot-Graph MCP server.

Rule for AI Agents: Run `supergraph` from the repository root BEFORE blind `grep`/`find`. Artifacts are structured in `.supergraph/{context,reports,diagrams,diffs,harvest}/` with `.supergraph/latest.<ext>` always updated. Use `--compact` or `--json` for scripts.

## Core Workflows

1. **AI Context & Patching**:
   - Task-driven context via BM25 + Personalized PageRank: `supergraph pack --task "add cache to billing" -b 65`
   - Targeted mission packet / LCOM4 micro-step: `supergraph pack <target> [-b 65 | --step 1]`
   - Brick Technical Passport (diagnosis + golden exemplar + `.d.ts`/DTOs + `@adr` invariants): `supergraph spec <target> -c`
   - 3-tier fuzzy patcher (`difft`/`delta` preview + atomic rollback): `supergraph apply -c -d`
   - Session relay for fresh chats: `supergraph handoff --note "..." -c`

2. **Architecture MRI, Bricks, Harvester & Lego**:
   - Graph MRI (Dominator SPOFs, Betweenness Bridges, Louvain Alignment, Martin Main Sequence): `supergraph mri`
   - Brick Radar (Inventory, Missing Bricks, Cracked Monoliths): `supergraph bricks`
   - Package & Design-System intelligence (Astryx/NPM/Python/Go): `supergraph adoption [pkg|auto]`
   - GitHub Brick Harvester & Transplant Passport: `supergraph harvest owner/repo [--atlas | <Target>]`
   - Lego operations & in-memory simulation: `supergraph lego unify|move|swap` | `supergraph what-if cut|drop` | `supergraph weight`
   - Automated LCOM4 monolith splitter & vertical-slice scaffolder: `supergraph split <file> --apply` | `supergraph scaffold feature <Name> -d <domain>`

3. **Flows, Atlas, Async Events & Docker Infra**:
   - End-to-End flow & Process Atlas (Mermaid + D2): `supergraph flow <target> [--d2]` | `supergraph atlas [--d2]`
   - Async queue/event linker (`publish` <-> `consumer`): `supergraph events`
   - Docker/Compose runtime graph & 3-tier ENV parity: `supergraph infra [--d2 --strict]`

4. **Security, Contracts, i18n, UX & Git/CI Pipelines**:
   - AppSec + Reachable CVE (`osv-scanner`) + `gitleaks`: `supergraph sec --strict`
   - Bidirectional contracts, DDD boundaries, UX/WCAG, subdomain i18n: `supergraph contracts` | `supergraph boundaries --strict` | `supergraph ux` | `supergraph i18n [--map | --sync]`
   - Meta Stacked Micro-Diffs & isolated sandboxes: `supergraph stack [--apply]` | `supergraph worktree list|add|remove`
   - Toolchain doctor, declarative pipelines & Flight-Readiness Gate: `supergraph doctor` | `supergraph pipe quick|release` | `supergraph preflight --strict`

## Native Hot-Graph MCP Server
   `claude mcp add supergraph -- ~/.local/bin/supergraph mcp`
