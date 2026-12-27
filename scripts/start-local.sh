#!/usr/bin/env bash
# Start the local finance stack: folder watcher, Streamlit dashboard, and the
# phone API. Linux/macOS counterpart of start-local.ps1.
#
# Usage: ./scripts/start-local.sh [--no-browser]
# Environment overrides: FINANCE_API_HOST (default 0.0.0.0),
#                        FINANCE_API_PORT (default 8502)
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv_python="$repo_root/.venv-local/bin/python"
data_dir="$repo_root/local_data"
log_dir="$data_dir/logs"
process_file="$data_dir/local-processes.json"
dashboard_port=8501
api_host="${FINANCE_API_HOST:-0.0.0.0}"
api_port="${FINANCE_API_PORT:-8502}"
no_browser=0

# Guarded for bash 3.2 (macOS), where "$@" with no arguments trips set -u.
if [ "$#" -gt 0 ]; then
  for arg in "$@"; do
    case "$arg" in
      --no-browser) no_browser=1 ;;
      *)
        echo "Unknown option: $arg" >&2
        echo 'Usage: ./scripts/start-local.sh [--no-browser]' >&2
        exit 1
        ;;
    esac
  done
fi

if [ ! -x "$venv_python" ]; then
  echo 'Local environment not found. Run ./scripts/setup-local.sh first.' >&2
  exit 1
fi
case "$api_port" in
  ''|*[!0-9]*)
    echo "FINANCE_API_PORT must be a numeric port (got '$api_port')." >&2
    exit 1
    ;;
esac

# Echo the PIDs of running finance-stack processes whose command line matches
# the given extended regular expression. Only Python processes are considered,
# so unrelated tools that happen to mention the module names are ignored.
stack_pids() {
  local pattern="$1"
  ps -eo pid=,comm=,command= 2>/dev/null | FINANCE_PS_PATTERN="$pattern" awk '
    tolower($2) ~ /python/ && $0 ~ ENVIRON["FINANCE_PS_PATTERN"] { print $1 }'
}

# Echo a short description of the process listening on a TCP port, if any.
port_owners() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | awk 'NR > 1 { print $1" (PID "$2")" }' | sort -u
  fi
}

# Exit 0 when the port is already in use, exit 1 when it is free.
port_in_use() {
  "$venv_python" - "$1" <<'PY'
import socket
import sys

probe = socket.socket()
try:
    probe.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(0)
finally:
    probe.close()
sys.exit(1)
PY
}

assert_port_free() {
  local port="$1" purpose="$2" owners owner_text
  if port_in_use "$port"; then
    owners="$(port_owners "$port" | awk '{ printf "%s%s", (NR > 1 ? ", " : ""), $0 }' || true)"
    if [ -n "$owners" ]; then
      owner_text=" by $owners"
    else
      owner_text=''
    fi
    echo "$purpose port $port is already in use$owner_text. Stop the process using it (run ./scripts/stop-local.sh to stop this project's stack) and try again." >&2
    exit 1
  fi
}

# Health-check the dashboard and the phone API from the Python side so the
# script does not depend on curl being installed.
stack_ready() {
  "$venv_python" - "$dashboard_port" "$api_port" <<'PY'
import sys
import urllib.request

dashboard_port, api_port = sys.argv[1], sys.argv[2]
try:
    with urllib.request.urlopen(
        f"http://127.0.0.1:{dashboard_port}/_stcore/health", timeout=2
    ) as response:
        if response.status != 200:
            sys.exit(1)
    with urllib.request.urlopen(
        f"http://127.0.0.1:{api_port}/api/ping", timeout=2
    ) as response:
        body = response.read().decode("utf-8", "replace")
except Exception:
    sys.exit(1)
sys.exit(
    0
    if '"service": "personal-finance-tracker"' in body
    or '"service":"personal-finance-tracker"' in body
    else 1
)
PY
}

# Best-effort list of non-loopback IPv4 addresses so the phone app can be
# pointed at this machine over Tailscale or home Wi-Fi.
phone_addresses() {
  {
    if command -v ip >/dev/null 2>&1; then
      ip -4 -o addr show scope global 2>/dev/null | awk '{ print $4 }' | cut -d/ -f1
    elif hostname -I >/dev/null 2>&1; then
      hostname -I 2>/dev/null
    else
      ifconfig 2>/dev/null | awk '/inet /{ print $2 }'
    fi
  } 2>/dev/null | tr ' ' '\n' |
    grep -E '^([0-9]{1,3}\.){3}[0-9]{1,3}$' |
    grep -v '^127\.' | grep -v '^169\.254\.' |
    sort -u || true
}

running_pids="$(
  {
    stack_pids '-m scripts\.local_ingestion'
    stack_pids '-m streamlit run .*local_dashboard\.py'
    stack_pids '-m scripts\.mobile_api'
  } | sort -un | awk '{ printf "%s%s", (NR > 1 ? ", " : ""), $0 }'
)" || true
if [ -n "$running_pids" ]; then
  echo "A finance stack is already running (PIDs $running_pids). Run ./scripts/stop-local.sh first, or keep using it. Dashboard: http://127.0.0.1:$dashboard_port, API: http://127.0.0.1:$api_port" >&2
  exit 1
fi

assert_port_free "$dashboard_port" 'Dashboard'
assert_port_free "$api_port" 'Phone API'

mkdir -p "$data_dir" "$log_dir"
export FINANCE_DATA_DIR="$data_dir"

cd "$repo_root"
nohup "$venv_python" -m scripts.local_ingestion --data-dir "$data_dir" --interval 10 \
  >>"$log_dir/watcher.log" 2>&1 &
watcher_pid=$!

nohup "$venv_python" -m streamlit run scripts/local_dashboard.py \
  --server.headless=true --server.address=127.0.0.1 --server.port "$dashboard_port" \
  >>"$log_dir/dashboard.log" 2>&1 &
dashboard_pid=$!

nohup "$venv_python" -m scripts.mobile_api --data-dir "$data_dir" --host "$api_host" --port "$api_port" \
  >>"$log_dir/api.log" 2>&1 &
api_pid=$!

cat >"$process_file" <<EOF
{
  "watcher_pid": $watcher_pid,
  "dashboard_pid": $dashboard_pid,
  "api_pid": $api_pid,
  "dashboard_port": $dashboard_port,
  "api_host": "$api_host",
  "api_port": $api_port,
  "started_at": "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
}
EOF

ready=0
exited_name=''
for _attempt in $(seq 1 30); do
  sleep 0.5
  if ! kill -0 "$watcher_pid" 2>/dev/null; then exited_name='Watcher'; break; fi
  if ! kill -0 "$dashboard_pid" 2>/dev/null; then exited_name='Dashboard'; break; fi
  if ! kill -0 "$api_pid" 2>/dev/null; then exited_name='Phone API'; break; fi
  if stack_ready; then ready=1; break; fi
done

if [ "$ready" -ne 1 ]; then
  for pid in "$watcher_pid" "$dashboard_pid" "$api_pid"; do
    kill "$pid" 2>/dev/null || true
  done
  sleep 1
  for pid in "$watcher_pid" "$dashboard_pid" "$api_pid"; do
    kill -9 "$pid" 2>/dev/null || true
  done
  rm -f "$process_file"
  if [ -n "$exited_name" ]; then
    echo "$exited_name exited during startup. The partial stack was stopped; check the logs in $log_dir and try again." >&2
  else
    echo "The local stack did not become ready (dashboard http://127.0.0.1:$dashboard_port, API http://127.0.0.1:$api_port). The partial stack was stopped; check the logs in $log_dir and try again." >&2
  fi
  exit 1
fi

if [ "$no_browser" -ne 1 ]; then
  if command -v xdg-open >/dev/null 2>&1; then
    ( xdg-open "http://127.0.0.1:$dashboard_port" >/dev/null 2>&1 & ) || true
  elif command -v open >/dev/null 2>&1; then
    ( open "http://127.0.0.1:$dashboard_port" >/dev/null 2>&1 & ) || true
  fi
fi

echo "Watcher started (PID $watcher_pid). Log: $log_dir/watcher.log"
echo "Dashboard started (PID $dashboard_pid): http://127.0.0.1:$dashboard_port"
echo "Phone API started (PID $api_pid): http://127.0.0.1:$api_port (listening on $api_host). Log: $log_dir/api.log"

phone_url_list="$(phone_addresses | while read -r address; do
  [ -n "$address" ] && echo "http://$address:$api_port"
done | awk '{ printf "%s%s", (NR > 1 ? ", " : ""), $0 }')" || true
if [ -n "$phone_url_list" ]; then
  echo "Phone server address(es): $phone_url_list"
fi

echo "Account: create a username and PIN on first launch in the dashboard or the Android app (stored in $data_dir/account.json)."
echo 'On your phone, join the same Wi-Fi and open the Android app: it finds this desktop automatically. For Tailscale or other networks, enter the server address in the app Settings. See MOBILE_APP.md.'
echo 'Stop all three with: ./scripts/stop-local.sh'