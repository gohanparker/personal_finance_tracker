#!/usr/bin/env bash
# Stop the local finance stack (launcher, watcher, dashboard, phone API)
# started by start-local.sh. Linux/macOS counterpart of stop-local.ps1.
#
# Usage: ./startup/stop-local.sh
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
process_file="$repo_root/local_data/local-processes.json"

target_names=('Launcher' 'Watcher' 'Dashboard' 'Phone API')
target_patterns=(
  'scripts/start_local\.py'
  '-m scripts\.local_ingestion'
  '-m streamlit run .*local_dashboard\.py'
  '-m scripts\.mobile_api'
)

# Echo the PIDs of running finance-stack processes whose command line matches
# the given extended regular expression. Only Python processes are considered,
# so unrelated tools that happen to mention the module names are ignored.
stack_pids() {
  local pattern="$1"
  ps -eo pid=,comm=,command= 2>/dev/null | FINANCE_PS_PATTERN="$pattern" awk '
    tolower($2) ~ /python/ && $0 ~ ENVIRON["FINANCE_PS_PATTERN"] { print $1 }'
}

stopped=0
index=0
while [ "$index" -lt "${#target_patterns[@]}" ]; do
  name="${target_names[$index]}"
  pattern="${target_patterns[$index]}"
  for pid in $(stack_pids "$pattern"); do
    # The process may have exited between the scan and the signal; skip it.
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      echo "Stopped $name (PID $pid)."
      stopped=$((stopped + 1))
    fi
  done
  index=$((index + 1))
done

# Give the processes a moment to shut down, then force-kill any survivors.
if [ "$stopped" -gt 0 ]; then
  sleep 1
  index=0
  while [ "$index" -lt "${#target_patterns[@]}" ]; do
    for pid in $(stack_pids "${target_patterns[$index]}"); do
      kill -9 "$pid" 2>/dev/null || true
    done
    index=$((index + 1))
  done
fi

if [ -f "$process_file" ]; then
  rm -f "$process_file"
fi

if [ "$stopped" -eq 0 ]; then
  echo 'No running finance processes were found.'
fi