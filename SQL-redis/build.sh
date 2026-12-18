#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source ./util.sh

info_message "Installing dependencies"
uv sync --locked

if [[ ! -f .env ]]; then
    info_message "Creating local environment file"
    cp .env.example .env
else
    info_message "Keeping existing .env file"
fi

if [[ -z "${API_PORT:-}" && -f .env ]]; then
    API_PORT=$(sed -n 's/^API_PORT=\([0-9][0-9]*\)$/\1/p' .env | tail -1)
fi
API_PORT=${API_PORT:-8000}
if lsof -nP -iTCP:"$API_PORT" -sTCP:LISTEN; then
    fail_message "Port $API_PORT is already in use. Stop the running API with ./stop_server.sh or choose a free API_PORT in .env."
    exit 1
fi

info_message "Starting PostgreSQL, pgAdmin, Redis and Redis Insight"
docker compose up -d --wait --wait-timeout 120

info_message "Starting FastAPI at http://127.0.0.1:$API_PORT"
exec uv run uvicorn api:app --host 127.0.0.1 --port "$API_PORT" --reload
