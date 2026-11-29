#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
project="implicity-api-check-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
service=api-development

# Supply the interpolation values Compose requires for this isolated check.
export HERMES_API_KEY=api-check POSTHOG_DB_PASSWORD=api-check
export POSTHOG_CH_PASSWORD=api-check POSTHOG_SECRET=api-check
export POSTHOG_ENCRYPTION_SALT_KEYS=api-check
compose() {
    docker compose --env-file /dev/null -f compose.yaml -p "$project" --profile development "$@"
}

compose config --format json | python3 -c '
import json
import sys

service = json.load(sys.stdin)["services"][sys.argv[1]]
dockerfile = service["build"]["dockerfile_inline"]
if not any(line.split() == ["RUN", "uv", "sync", "--all-packages", "--locked"]
           for line in dockerfile.splitlines()):
    sys.exit("API image must run uv sync --all-packages --locked")
' "$service"

cleanup() {
    local status=$?
    if (( status != 0 )); then
        compose logs --tail=50 "$service" >&2 || true
    fi
    if ! compose down --volumes --rmi local && (( status == 0 )); then
        status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf 'Checking %s in Compose project %s\n' "$service" "$project"
compose --progress plain build --no-cache "$service"
compose up -d --no-build --no-deps --pull never --wait --wait-timeout 60 "$service"
compose exec -T "$service" python - <<'PY'
import http.client
import sys

connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
connection.request("GET", "/health")
status = connection.getresponse().status
print(f"GET /health {status}")
if status != 200:
    sys.exit("Expected HTTP 200 from /health")
PY
