#!/usr/bin/env bash
# Runs the temporary chat storage tests against a disposable PostgreSQL, as well as SQLite.
# The storage rule is that no query depends on one database, so both must keep the same
# guarantees: no message or claimed spec outlives a left or expired temporary chat.
set -euo pipefail

cd "$(dirname "$0")/.."
project="implicity-postgres-check-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export POSTGRES_CHECK_PORT="$port"
compose() { docker compose -p "$project" -f scripts/postgres-storage.compose.yaml "$@"; }
trap 'compose down --volumes >/dev/null 2>&1 || true' EXIT

compose up -d --wait --wait-timeout 120 >/dev/null
IMPLICITY_TEST_POSTGRES_URL="postgresql+psycopg://postgres:check@127.0.0.1:$port/check" \
  uv run --locked --with "psycopg[binary]==3.2.13" pytest api/tests/test_temporary_chat_storage.py -q
