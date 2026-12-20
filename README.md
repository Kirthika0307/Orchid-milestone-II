# CDSCO Oncology Approvals Assistant

An AI-powered assistant that helps users find and understand cancer injectables and vaccines approved in India. Every answer is grounded in, and cites, public CDSCO approval records.

> **For information only; consult a qualified oncologist.** This is not a medical advisor and is not affiliated with CDSCO.

**Status:** Phase 1 (ingestion) in progress. The pipeline crawls, extracts, normalises and tags CDSCO approval PDFs. It has been tested on generated PDFs only; no real CDSCO data is loaded yet, and there is no search yet.

## Documents

| Document | What it covers |
|---|---|
| [docs/problemstatement.md](docs/problemstatement.md) | Requirements |
| [docs/architecture.md](docs/architecture.md) | System design |
| [docs/implementation-plan.md](docs/implementation-plan.md) | Phases, tasks and exit criteria |
| [docs/edge-case.md](docs/edge-case.md) | Edge cases and how each is handled |
| [docs/eval.md](docs/eval.md) | Evaluation suites, metrics and gates |

## Prerequisites

- **Docker Desktop** (with Docker Compose v2.24 or later), for PostgreSQL and the full stack.
- **Python 3.12**, for running tests, linters and migrations on your machine.
- `make` is optional. On Windows, use `.\scripts\dev.ps1 <task>` instead; it has the same tasks.

## Quick start

```bash
cp .env.example .env          # then change POSTGRES_PASSWORD, and DATABASE_URL to match
make up                       # or: .\scripts\dev.ps1 up
make migrate                  # or: .\scripts\dev.ps1 migrate
```

Then check:

- API health: <http://localhost:8000/api/health> should return `{"status": "ok", "db": "ok", ...}`
- API docs: <http://localhost:8000/docs>
- Placeholder web page: <http://localhost:3000>

## Development on your machine

```bash
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\Activate.ps1
make install                  # or: .\scripts\dev.ps1 install
pre-commit install

make lint typecheck test-unit
```

### Integration tests

The integration tests run the migrations against a real PostgreSQL database with pgvector. They **drop and recreate every table**, so they only run when `TEST_DATABASE_URL` is set, and it should point at a separate test database:

```bash
docker compose exec postgres createdb -U cdsco cdsco_test
export TEST_DATABASE_URL=postgresql+psycopg://cdsco:<password>@localhost:5432/cdsco_test
make test-integration
```

## Commands

| make | Windows | What it does |
|---|---|---|
| `make up` / `make down` | `.\scripts\dev.ps1 up` / `down` | Start / stop the Docker stack |
| `make migrate` | `.\scripts\dev.ps1 migrate` | Apply database migrations |
| `make test` | `.\scripts\dev.ps1 test` | Unit tests, then integration tests |
| `make lint` / `make format` | `lint` / `format` | Check / fix code style (ruff, black) |
| `make typecheck` | `typecheck` | Run mypy |
| `make ingest` | `ingest` | Run the ingestion pipeline into the database |
| `make evals` | `evals` | Run the eval harness offline |

## Running the pipeline

```powershell
# Fixture PDFs only, results to a file; no database and no network
.\.venv\Scripts\python -m ingestion.pipeline --offline --dry-run data/dry-run.jsonl

# Crawl CDSCO and load into the database
.\.venv\Scripts\python -m ingestion.pipeline --source ct18_rdna

# Score a dry run against the gold sets in evals/gold/
.\.venv\Scripts\python evals/run_evals.py extraction --predictions data/dry-run.jsonl
```

`--offline` reads PDFs from `tests/fixtures/pdfs/<source_id>/`. `--reprocess` runs extraction and tagging again on documents already loaded. Rows that fail validation go to the `review_queue` table rather than `approval_records`.

## Settings

All settings are environment variables; see [.env.example](.env.example). The API refuses to start if `DATABASE_URL` is missing, and the error names the missing setting without printing any values. Without `ANTHROPIC_API_KEY` the API still starts, with AI answers turned off.

## Project layout

```
app/            FastAPI app: settings, database models, API routes
ingestion/      Offline pipeline: crawl, register, extract, normalise, tag, store
migrations/     Alembic migrations
config/         Source registry, header maps, oncology dictionary, keyword rules
evals/          Gold sets and the evaluation harness
tests/          Unit and integration tests, PDF fixtures
web/            Front end (placeholder page until Phase 5)
scripts/        Windows task runner
docs/           Requirements, design, plan, edge cases, evaluation plan
```

## Licence

No licence has been chosen yet.
