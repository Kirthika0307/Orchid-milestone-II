# CDSCO Oncology Approvals Assistant

An AI-powered assistant that helps users find and understand cancer injectables and vaccines approved in India. Every answer is grounded in, and cites, public CDSCO approval records.

> **For information only; consult a qualified oncologist.** This is not a medical advisor and is not affiliated with CDSCO.

**Status:** Phase 2 (search without an LLM) in progress. The pipeline crawls, extracts, normalises and tags CDSCO approval PDFs, and the API and a Streamlit prototype search the loaded records with filters and keywords. Both have been tested on generated PDFs only; no real CDSCO data is loaded yet, and there are no AI answers yet (Phase 3).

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
- Streamlit search prototype: <http://localhost:8501>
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

The integration tests run the migrations against a real PostgreSQL database with pgvector. They **empty every table**, so they use `TEST_DATABASE_URL`, which should point at a separate test database. Without it, the search API tests start a throwaway pgvector container with Testcontainers if Docker is running, and the rest are skipped:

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
| `make ui` | `ui` | Run the Streamlit prototype against the API (`API_BASE_URL`, default `http://localhost:8000`) |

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

## Search API

| Endpoint | What it returns |
|---|---|
| `POST /api/search` | `{query, filters, page, page_size}` → `results`, `total`, `resolved_filters`, `notices`, `no_match`, `dataset_version`, `data_as_of`; `answer` is null until Phase 3 |
| `GET /api/records/{id}` | One record with its raw source cells, page number and source link |
| `GET /api/facets` | Filter values with counts, and the valid controlled values |
| `GET /api/sources` | Source documents with fetch dates and record counts |

Filters: `cancer_types`, `product_categories`, `active_ingredients`, `brand_names`, `dosage_forms`, `manufacturers`, `strength`, `approval_year_min`/`max`, `origin`, `is_biosimilar`, `include_supportive`. Values within one filter are OR'ed; filters are AND'ed. Unknown controlled values and reversed year ranges are rejected with a 422 that says why. Brand names and misspellings resolve to the ingredient ("Herceptin" → trastuzumab), and the response says so in `notices`.

Every response carries the disclaimer, in the JSON body and the `X-Disclaimer` header. To check the latency target on a loaded database: `python scripts/bench_search.py`.

## Settings

All settings are environment variables; see [.env.example](.env.example). The API refuses to start if `DATABASE_URL` is missing, and the error names the missing setting without printing any values. Without `ANTHROPIC_API_KEY` the API still starts, with AI answers turned off.

## Project layout

```
app/            FastAPI app: settings, models, API routes, search, guardrails, Streamlit UI
ingestion/      Offline pipeline: crawl, register, extract, normalise, tag, store
migrations/     Alembic migrations
config/         Source registry, header maps, oncology dictionary, keyword rules
evals/          Gold sets and the evaluation harness
tests/          Unit and integration tests, PDF fixtures
web/            Front end (placeholder page until Phase 5)
scripts/        Windows task runner, search benchmark
docs/           Requirements, design, plan, edge cases, evaluation plan
```

## Licence

No licence has been chosen yet.
