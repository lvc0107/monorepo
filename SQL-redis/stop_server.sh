#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source ./util.sh

# Match the reloader from this checkout, even if API_PORT has changed.
api_pids() {
    ps -axww -o pid=,command= | awk -v server="$(pwd -P)/.venv/bin/uvicorn" '
        index($0, server " api:app ") && / --reload( |$)/ { print $1 }
    '
}

pids=$(api_pids)
if [[ -n "$pids" ]]; then
    info_message "Stopping FastAPI"
    for pid in $pids; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    for ((i=0; i<100; i++)); do
        pids=$(api_pids)
        [[ -z "$pids" ]] && break
        sleep 0.1
    done
fi

info_message "Stopping Docker Compose services"
docker compose down
if [[ -n "$pids" ]]; then
    fail_message "FastAPI is still running (PID $pids). Check the server terminal."
    exit 1
fi
