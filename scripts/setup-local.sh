#!/usr/bin/env bash
# Create the local Python environment, install dependencies, and initialize
# the local finance database. Linux/macOS counterpart of setup-local.ps1.
#
# Usage: ./scripts/setup-local.sh
#        PYTHON_COMMAND=python3.14 ./scripts/setup-local.sh
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv_path="$repo_root/.venv-local"
venv_python="$venv_path/bin/python"
python_command="${PYTHON_COMMAND:-python3}"

if ! command -v "$python_command" >/dev/null 2>&1; then
  echo "Python was not found. Install Python 3.11 or newer (or set PYTHON_COMMAND to an existing interpreter), then rerun this script." >&2
  exit 1
fi

if [ ! -x "$venv_python" ]; then
  echo 'Creating the local Python environment...'
  "$python_command" -m venv "$venv_path"
fi

echo 'Installing the local database, PDF parser, and dashboard...'
"$venv_python" -m pip install --disable-pip-version-check -r "$repo_root/requirements-local.txt"

cd "$repo_root"
"$venv_python" -m scripts.local_ingestion --once

echo ''
echo 'Local setup complete.'
echo "Drop CSV and PDF files into: $repo_root/local_data/accounts"
echo 'Start the watcher and dashboard with: ./scripts/start-local.sh'