.PHONY: install lint lint-python lint-typescript test test-python test-typescript contracts-generate contracts-check contracts-runtime-check registry-generate registry-check token-styles-check up-development up-production down compose-api-check compose-smoke compose-access-smoke postgres-storage-check setup acceptance acceptance-stack acceptance-down

PNPM = npx --yes pnpm@12.23.0
NODE = node

install:
	uv sync --all-packages --locked
	$(PNPM) install --frozen-lockfile
	$(PNPM) --filter @implicity/web install:browsers

lint: contracts-check token-styles-check lint-python lint-typescript

lint-python:
	uv run ruff check api engine/python engine/demo contracts/python scripts

lint-typescript: contracts-check
	$(PNPM) lint

test: compose-api-check postgres-storage-check contracts-check contracts-runtime-check token-styles-check test-python test-typescript

contracts-generate:
	uv run --locked python scripts/generate-contracts.py
	$(PNPM) exec $(NODE) web/scripts/generate-registry-schemas.mjs
	$(PNPM) exec $(NODE) web/scripts/generate-event-validator.mjs

contracts-check:
	uv run --locked python scripts/generate-contracts.py --check
	$(PNPM) exec $(NODE) web/scripts/generate-registry-schemas.mjs --check
	$(PNPM) exec $(NODE) web/scripts/generate-event-validator.mjs --check

registry-generate:
	$(PNPM) exec $(NODE) web/scripts/generate-registry-schemas.mjs

registry-check:
	$(PNPM) exec $(NODE) web/scripts/generate-registry-schemas.mjs --check

token-styles-check:
	$(PNPM) exec node web/scripts/check-token-styles.mjs

contracts-runtime-check:
	uv run --locked python scripts/check-contracts-runtime.py

test-python:
	uv run pytest

test-typescript: lint-typescript
	$(PNPM) test

up-development:
	docker compose --profile development up --build -d --wait --wait-timeout 2700

up-production:
	docker compose --profile production up --build -d --wait --wait-timeout 2700

setup:
	uv run --no-project python scripts/setup.py --check-memory
	$(MAKE) install
	uv run --locked python scripts/setup.py

down:
	docker compose --profile development --profile production down --remove-orphans

compose-api-check:
	./scripts/compose-api-check.sh

compose-smoke:
	./scripts/compose-smoke.sh

compose-access-smoke:
	./scripts/compose-access-smoke.sh

postgres-storage-check:
	./scripts/postgres-storage-check.sh

acceptance:
	uv run --locked python scripts/acceptance.py fresh

acceptance-stack:
	uv run --locked python scripts/acceptance.py stack

acceptance-down:
	uv run --locked python scripts/acceptance.py teardown
