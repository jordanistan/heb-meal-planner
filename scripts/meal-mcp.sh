#!/usr/bin/env bash
# This command is an MCP stdio transport: never print to stdout.
set -euo pipefail
cd "$(dirname "$0")/.."
exec docker compose --env-file .env.private -f compose.private.yml exec -T meal-web python -m app.mcp_server
