#!/bin/sh
# NiOwl Streamable HTTP MCP launcher for macOS / Linux (and Git Bash). Zero external dependencies.
#
#   sh http_mcp/start.sh
#   sh http_mcp/start.sh --client claude-code --tunnel tailscale
#
# Python is found in this order: $NIOWL_PYTHON, python3, python.
set -eu

DIR=$(cd "$(dirname "$0")" && pwd)
PY=""
for c in "${NIOWL_PYTHON:-}" python3 python; do
  [ -n "$c" ] || continue
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PY="$c"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "NiOwl HTTP MCP: Python 3.8+ not found. Install Python or set NIOWL_PYTHON." >&2
  exit 1
fi
exec "$PY" -I -B "$DIR/niowl_http_mcp.py" "$@"
