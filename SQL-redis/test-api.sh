#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
if [[ -z "${API_PORT:-}" && -f .env ]]; then
    API_PORT=$(sed -n 's/^API_PORT=\([0-9][0-9]*\)$/\1/p' .env | tail -1)
fi
base_url=http://127.0.0.1:${API_PORT:-8000}

request() {
    local method=$1 path=$2
    shift 2
    printf '\n%s %s\n' "$method" "$path" >&2
    if [[ $method == GET ]]; then set -- --include "$@"; fi
    curl --silent --show-error --fail-with-body --max-time 15 \
        -X "$method" "$base_url$path" "$@" --write-out '\n'
}

# Use the new product's ID so repeated runs never buy an existing product.
created=$(request POST /products -H 'Content-Type: application/json' \
    -d '{"name":"Mouse","stock":10}') || { printf '%s\n' "$created" >&2; exit 1; }
printf '%s\n' "$created"
id=$(python3 -c 'import json, sys; print(int(json.load(sys.stdin)["id"]))' <<< "$created")

request GET /products
request GET "/product/$id"
request GET "/product/$id"
request POST "/buy/$id?quantity=2"
request GET "/product/$id"
request GET /products
printf 'Redis Insight keys: product:%s and products:all (5 minute TTL)\n' "$id"
