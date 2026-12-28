#!/usr/bin/env bash
# Start the local finance stack in this terminal: folder watcher, Streamlit
# dashboard, and phone API. Linux/macOS wrapper for scripts/start_local.py;
# closing this terminal or pressing Ctrl+C stops all three services.
#
# Usage: ./scripts/start-local.sh [--no-browser]
# Environment overrides: FINANCE_API_HOST (default 0.0.0.0),
#                        FINANCE_API_PORT (default 8502)
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv_python="$repo_root/.venv-local/bin/python"

if [ ! -x "$venv_python" ]; then
  echo 'Local environment not found. Run ./scripts/setup-local.sh first.' >&2
  exit 1
fi

exec "$venv_python" "$repo_root/scripts/start_local.py" "$@"
