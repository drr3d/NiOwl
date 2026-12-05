#!/bin/sh
# NiOwl plugin installer for macOS / Linux (and Git Bash). Skills are linked with symlinks.
#
#   sh install.sh claude              prepare the Claude Code plugin (then /plugin marketplace add + /plugin install)
#   sh install.sh agy                 Antigravity CLI: native plugin in ~/.gemini/config/plugins/niowl (MCP, skills, hooks, rules)
#   sh install.sh all
#   sh install.sh uninstall agy       undo exactly what install did
#   sh install.sh update              refresh the installed copy
#   sh install.sh status
#   sh install.sh pair claude [--url URL] [--kb]   ask the owner for access (approve in NIRINA Konsol)
#
# Options: --user-home DIR, --niowl-home DIR, --python PATH, --force. The work is done by installer/niowl_install.py
# (standard library Python). Python is found in this order: $NIOWL_PYTHON, python3, python.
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
  echo "NiOwl installer: Python 3.8+ not found. Install Python or set NIOWL_PYTHON." >&2
  exit 1
fi
exec "$PY" -I -B "$DIR/installer/niowl_install.py" "$@"
