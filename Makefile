# Developer commands (task P0.9). On Windows without make, use scripts/dev.ps1.

COMPOSE ?= docker compose
PYTHON ?= python

.PHONY: help install up down logs migrate test test-unit test-integration lint format typecheck ingest evals ui load-test

help:
	@echo "install           Install the project and dev tools into the current Python"
	@echo "up / down         Start / stop the Docker stack"
	@echo "logs              Follow the Docker stack's logs"
	@echo "migrate           Apply database migrations (inside Docker)"
	@echo "test              Unit tests, then integration tests if TEST_DATABASE_URL is set"
	@echo "lint / format     Check / fix code style"
	@echo "typecheck         Run mypy"
	@echo "ingest            Run the ingestion pipeline in the worker container"
	@echo "evals             Run the eval harness offline"
	@echo "ui                Run the Streamlit prototype against the local API"
	@echo "load-test         Check search latency with 20 concurrent users"

install:
	$(PYTHON) -m pip install -e ".[api,ingestion,ui,dev]"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(COMPOSE) run --rm api alembic upgrade head

test: test-unit test-integration

test-unit:
	$(PYTHON) -m pytest tests/unit

test-integration:
	$(PYTHON) -m pytest tests/integration

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m black --check .

format:
	$(PYTHON) -m ruff check --fix .
	$(PYTHON) -m black .

typecheck:
	$(PYTHON) -m mypy

ingest:
	$(COMPOSE) run --rm --no-deps worker python -m ingestion.pipeline

evals:
	$(PYTHON) evals/run_evals.py all --offline

ui:
	$(PYTHON) -m streamlit run app/ui/streamlit_app.py

load-test:
	$(PYTHON) scripts/load_test.py --url http://localhost:8000
