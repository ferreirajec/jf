.PHONY: up down logs smoke migrate migration backend-install backend-dev backend-test frontend-install frontend-dev frontend-test test

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

# Run against the stack started by `make up`.
smoke:
	ADMIN_PASSWORD="$${ADMIN_PASSWORD:-$$(grep ^FIRST_ADMIN_PASSWORD= .env | cut -d= -f2-)}" scripts/smoke-test.sh

migrate:
	cd backend && .venv/bin/alembic upgrade head

# Usage: make migration m="add racks table"
migration:
	cd backend && .venv/bin/alembic revision --autogenerate -m "$(m)"

backend-install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

backend-dev: migrate
	cd backend && .venv/bin/uvicorn app.main:app --reload

backend-test:
	cd backend && .venv/bin/ruff check . && .venv/bin/pytest -q

frontend-install:
	cd frontend && npm ci

frontend-dev:
	cd frontend && npm run dev

frontend-test:
	cd frontend && npm test && npm run build

test: backend-test frontend-test
