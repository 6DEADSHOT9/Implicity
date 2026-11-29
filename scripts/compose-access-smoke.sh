#!/usr/bin/env bash
# Runs the web and API services in an isolated Compose project and checks the decided access
# behaviour (ADR 0030): the app opens from this machine with no passcode, other devices need it,
# containers on this machine count as this machine, and /mcp is reachable only on the internal
# network. Set COMPOSE_FILE to use a different file, and WEB_PORT to pick the web port.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
project="implicity-access-$$-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
export COMPOSE_PROJECT_NAME="$project" WEB_PORT="${WEB_PORT:-5391}"
export HERMES_API_KEY=smoke TZ=UTC POSTHOG_DB_PASSWORD=x POSTHOG_CH_PASSWORD=x POSTHOG_SECRET=x POSTHOG_ENCRYPTION_SALT_KEYS=x
passcode=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
proxy_secret=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
export IMPLICITY_PASSCODE="$passcode" IMPLICITY_PROXY_SECRET="$proxy_secret"
curl_image=curlimages/curl:8.11.1
dc() { docker compose --profile development "$@"; }
cleanup() { dc down --volumes --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

dc up --build -d --no-deps --wait --wait-timeout 600 api-development web-development
dc exec -T api-development uv run --locked alembic -c api/alembic.ini upgrade head >/dev/null

failures=0
expect() { # expect <wanted> <label> <got>
  if [ "$3" = "$1" ]; then echo "ok   $2: $3"; else echo "FAIL $2: wanted $1, got $3" >&2; failures=$((failures + 1)); fi
}
json() { python3 -c "import sys, json; print(json.load(sys.stdin)$1)"; }
host() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
network="${project}_app"
# A client on the stack's internal network, like Hermes or any other container. An allowed Host,
# so Vite's own host check is not what refuses a request to the dev server.
peer() { docker run --rm --network "$network" "$curl_image" -s -o /dev/null -m 10 -w '%{http_code}' "$@" 2>/dev/null || true; }
peer_body() { docker run --rm --network "$network" "$curl_image" -s -m 10 "$@" 2>/dev/null || true; }
web=http://127.0.0.1:$WEB_PORT
api=http://api-development:8000

echo "== what is published =="
expect "127.0.0.1:$WEB_PORT" "the web port binds loopback only" "$(dc port web-development 5173)"
expect "" "the API, and so /mcp, publishes no port" "$(dc port api-development 8000 2>/dev/null || true)"

echo "== this machine, through the published port, with no credentials =="
expect 200 "list" "$(host "$web/api/conversations")"
conversation=$(curl -s -X POST "$web/api/conversations" | json '["id"]')
expect 200 "reopen" "$(host "$web/api/conversations/$conversation")"
expect 404 "consent is unanswered at first" "$(host "$web/consent")"
choices='{"memory":true,"deleted_drafts":false,"state_inference":true}'
expect 200 "consent is saved" "$(host -X PUT -H 'content-type: application/json' -d "$choices" "$web/consent")"
expect "$choices" "consent is read back by any browser" "$(curl -s "$web/consent" | python3 -c 'import sys, json; print(json.dumps(json.load(sys.stdin), separators=(",", ":")))')"
expect 422 "consent with a fourth question is refused" "$(host -X PUT -H 'content-type: application/json' -d '{"memory":true,"deleted_drafts":true,"state_inference":true,"extra":true}' "$web/consent")"

echo "== a temporary chat is never listed and is deleted when left =="
temporary=$(curl -s -X POST -H 'content-type: application/json' -d '{"temporary":true}' "$web/api/conversations" | json '["id"]')
expect 0 "not listed" "$(curl -s "$web/api/conversations" | grep -c "$temporary" || true)"
expect 204 "leaving deletes it" "$(host -X DELETE "$web/api/conversations/$temporary")"
expect 404 "and it is gone" "$(host "$web/api/conversations/$temporary")"
expect 404 "an ordinary chat cannot be deleted this way" "$(host -X DELETE "$web/api/conversations/$conversation")"
expect 200 "and is still there" "$(host "$web/api/conversations/$conversation")"

echo "== the tool server is not reachable through the published port =="
mcp_init='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}'
through_web=$(curl -s -X POST -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' -d "$mcp_init" "$web/mcp" || true)
expect 0 "no MCP answer through the web port" "$(printf '%s' "$through_web" | grep -c 'serverInfo' || true)"

echo "== Hermes's position: a client on the internal network, no passcode =="
headers=$(mktemp)
init=$(docker run --rm --network "$network" "$curl_image" -s -m 20 -D - -o /dev/null -X POST -H 'content-type: application/json' \
  -H 'accept: application/json, text/event-stream' -d "$mcp_init" "$api/mcp" 2>/dev/null || true)
printf '%s' "$init" > "$headers"
session=$(grep -i '^mcp-session-id:' "$headers" | tr -d '\r' | awk '{print $2}')
rm -f "$headers"
expect 200 "initialize" "$(printf '%s' "$init" | head -1 | awk '{print $2}')"
if [ -n "$session" ]; then
  peer_body -X POST -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' -H "mcp-session-id: $session" \
    -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' "$api/mcp" >/dev/null
  tools=$(peer_body -X POST -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' -H "mcp-session-id: $session" \
    -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' "$api/mcp")
  expect 2 "lists the tools" "$(printf '%s' "$tools" | grep -o '"name":"\(catalogue\|render\)"' | sort -u | wc -l | tr -d ' ')"
else
  echo "FAIL initialize returned no session" >&2
  failures=$((failures + 1))
fi
expect 401 "through a proxy hop, /mcp needs the passcode" "$(peer -X POST -H 'content-type: application/json' -H 'X-Forwarded-For: 203.0.113.7' -d "$mcp_init" "$api/mcp")"

echo "== another device, simulated by a client that is not this machine =="
# Straight at the API, a container's own address is what counts. The passcode is the only way in.
expect 401 "no credentials" "$(peer "$api/api/conversations")"
expect 401 "wrong passcode" "$(peer -u me:wrong "$api/api/conversations")"
expect 200 "passcode" "$(peer -u "me:$passcode" "$api/api/conversations")"
expect 401 "claims to be this machine" "$(peer -H 'X-Forwarded-For: 127.0.0.1' "$api/api/conversations")"
expect 401 "claims to be this machine with a guessed secret" "$(peer -H 'X-Forwarded-For: 127.0.0.1' -H 'X-Implicity-Proxy-Secret: guess' "$api/api/conversations")"

echo "== containers on this machine count as this machine =="
expect 200 "a container reaches the dev server with no passcode" "$(peer -H 'Host: localhost:5173' http://web-development:5173/api/conversations)"
expect 200 "and reads consent from it" "$(peer -H 'Host: localhost:5173' http://web-development:5173/consent)"
expect 200 "this machine is still served afterwards" "$(host "$web/api/conversations")"

test "$failures" -eq 0 && echo "compose access smoke passed"
