#!/usr/bin/env bash
# Runs the web, API and host gate services in an isolated Compose project and checks who can
# use the app: this machine through the gate, and another container on the app network.
# Set COMPOSE_FILE to use a different file, and WEB_PORT to pick the gate's host port.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
project="implicity-access-$$-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
export COMPOSE_PROJECT_NAME="$project" WEB_PORT="${WEB_PORT:-5391}"
export HERMES_API_KEY=smoke TZ=UTC POSTHOG_DB_PASSWORD=x POSTHOG_CH_PASSWORD=x POSTHOG_SECRET=x POSTHOG_ENCRYPTION_SALT_KEYS=x
passcode=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
gate_secret=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
export IMPLICITY_PASSCODE="$passcode" IMPLICITY_PROXY_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))') IMPLICITY_HOST_GATE_SECRET="$gate_secret"
curl_image=curlimages/curl:8.11.1
dc() { docker compose --profile development "$@"; }
cleanup() { dc down --volumes --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

dc up --build -d --no-deps --wait --wait-timeout 600 api-development web-development web-host-gate
dc exec -T api-development uv run --locked alembic -c api/alembic.ini upgrade head >/dev/null

failures=0
expect() { # expect <wanted status> <label> <status>
  if [ "$3" = "$1" ]; then echo "ok   $2: $3"; else echo "FAIL $2: wanted $1, got $3" >&2; failures=$((failures + 1)); fi
}
host() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
network="${project}_app"
# An allowed Host, so Vite's own host check is not what refuses the request.
peer() { docker run --rm --network "$network" "$curl_image" -s -o /dev/null -m 10 -w '%{http_code}' -H 'Host: localhost:5173' "$@" 2>/dev/null || true; }
dev=http://web-development:5173/api/conversations

echo "== this machine, through the gate, with no credentials =="
base="http://127.0.0.1:$WEB_PORT/api/conversations"
expect 200 "list" "$(host "$base")"
conversation=$(curl -s -X POST "$base" | python3 -c 'import sys, json; print(json.load(sys.stdin)["id"])')
expect 200 "reopen" "$(host "$base/$conversation")"
temporary=$(curl -s -X POST -H 'content-type: application/json' -d '{"temporary":true}' "$base" | python3 -c 'import sys, json; print(json.load(sys.stdin)["id"])')
expect 0 "a temporary chat is not listed" "$(curl -s "$base" | grep -c "$temporary" || true)"

echo "== another container on the app network, through the dev server =="
expect 401 "no credentials" "$(peer "$dev")"
expect 401 "wrong passcode" "$(peer -u me:wrong "$dev")"
expect 200 "passcode" "$(peer -u "me:$passcode" "$dev")"
expect 401 "claims to be this machine" "$(peer -H 'X-Forwarded-For: 127.0.0.1' "$dev")"
expect 401 "guesses the gate's proof" "$(peer -H 'X-Implicity-Host-Gate: guess' -H 'X-Forwarded-For: 127.0.0.1' "$dev")"
expect 401 "sends the proof of another length" "$(peer -H "X-Implicity-Host-Gate: ${gate_secret}00" "$dev")"
# As many characters as the proof, more bytes. Built inside the container, because the Docker CLI
# would turn a raw 0xE9 argument into three replacement bytes.
malformed=$(docker run --rm --network "$network" -e PREFIX="${gate_secret:0:63}" "$curl_image" sh -c \
  'curl -s -o /dev/null -m 10 -w "%{http_code}" -H "Host: localhost:5173" -H "X-Implicity-Host-Gate: $PREFIX$(printf "\351")" http://web-development:5173/api/conversations' 2>/dev/null || true)
expect 401 "sends a malformed proof" "$malformed"
expect 401 "is still refused afterwards" "$(peer "$dev")"
expect 200 "this machine still works afterwards" "$(host "$base")"
expect 000 "cannot find the gate by its service name" "$(peer http://web-host-gate:5173/api/conversations)"

echo "== not asserted: what a container reaches at the gate's own address =="
# Docker Desktop shows the gate the same source address for traffic from this machine and from
# another container, and forwards host.docker.internal to the published port, so a container on this
# machine can reach the gate there and is treated as this machine. Reported so a change shows up.
gate_address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$(dc ps -q web-host-gate)" | awk '{print $1}')
echo "info container address $gate_address: $(peer "http://$gate_address:5173/api/conversations")"
echo "info host.docker.internal: $(peer "http://host.docker.internal:$WEB_PORT/api/conversations")"

test "$failures" -eq 0 && echo "compose access smoke passed"
