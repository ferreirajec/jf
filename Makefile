.PHONY: up down logs backend-install backend-dev backend-test frontend-install frontend-dev frontend-test test

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

backend-install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

backend-dev:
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
