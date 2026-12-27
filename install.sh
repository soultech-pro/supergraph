#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/soultech-pro/supergraph.git"

echo "==> Installing Supergraph v6.0 from ${REPO_URL}"

if ! command -v uv >/dev/null 2>&1; then
  echo "==> Installing uv (fast Python package & tool manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> Installing supergraph CLI via uv tool..."
uv tool install --force "git+${REPO_URL}"

echo "==> Checking & auto-installing available Go/Rust/Node companion binaries..."
supergraph doctor --install || true

echo ""
echo "[OK] Supergraph v6.0 installed!"
echo "  Run 'supergraph --help' or 'supergraph doctor' to verify your environment."
echo "  For Claude Code / Zed / Cursor MCP: claude mcp add supergraph -- \$(which supergraph) mcp"
