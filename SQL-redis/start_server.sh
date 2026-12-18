#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f .env ]]; then
    cp .env.example .env
fi

docker compose up --build -d --wait --wait-timeout 120
address=$(docker compose port api 8000)
echo "FastAPI documentation at http://$address/docs"
