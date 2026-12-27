# CDSCO Oncology Approvals Assistant

An AI-powered assistant that helps users find and understand cancer injectables and vaccines approved in India. Every answer is grounded in, and cites, public CDSCO approval records.

> **For information only; consult a qualified oncologist.** This is not a medical advisor and is not affiliated with CDSCO.

**Status:** Phase 5 is implemented; Phase 6 operational hardening is in progress. The Next.js OMII frontend provides search, filters, grounded answers, record details, comparison, trends, source coverage and CSV export. Phase 6 adds authenticated admin operations, scheduled ingestion, Redis-backed API controls and evaluation workflows. The API and ingestion pipeline have been tested with generated fixtures; no real CDSCO dataset is loaded in this repository yet, and production deployment is not configured.

## Documents

| Document | What it covers |
|---|---|
| [docs/problemstatement.md](docs/problemstatement.md) | Requirements |
| [docs/architecture.md](docs/architecture.md) | System design |
| [docs/implementation-plan.md](docs/implementation-plan.md) | Phases, tasks and exit criteria |
| [docs/edge-case.md](docs/edge-case.md) | Edge cases and how each is handled |
| [docs/eval.md](docs/eval.md) | Evaluation suites, metrics and gates |
| [docs/deployment-plan.md](docs/deployment-plan.md) | AWS rollout plan for the backend and Next.js frontend |
| [docs/runbook.md](docs/runbook.md) | Operations, security, restore and release blockers |
| [docs/data-dictionary.md](docs/data-dictionary.md) | Database tables and key fields |

## Prerequisites

- **Docker Desktop** (with Docker Compose v2.24 or later), for PostgreSQL and the full stack.
- **Python 3.12** and **Node.js 22+**, for running tests, linters and the web UI on your machine.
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
- Next.js OMII frontend: <http://localhost:3000>

The web container is included in `docker compose up -d --build`. For local frontend
development, keep the API running and use:

```powershell
cd web
npm ci
npm run dev
```

Regenerate TypeScript API definitions after changing FastAPI routes or request schemas,
then run the frontend checks:

```powershell
npm run api:types
npm run lint
npm run build
npx playwright install chromium
npm run test:e2e
```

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
| `make load-test` | `load-test` | Run the 20-user latency check against a running API |

## Running the pipeline

```powershell
# Fixture PDFs only, results to a file; no database and no network
.\.venv\Scripts\python -m ingestion.pipeline --offline --dry-run data/dry-run.jsonl

# Crawl CDSCO and load into the database
.\.venv\Scripts\python -m ingestion.pipeline --source ct18_rdna

# Check API latency with 20 concurrent users (requires loaded data)
.\.venv\Scripts\python scripts\load_test.py --url http://localhost:8000

# Score a dry run against the gold sets in evals/gold/
.\.venv\Scripts\python evals/run_evals.py extraction --predictions data/dry-run.jsonl
```

`--offline` reads PDFs from `tests/fixtures/pdfs/<source_id>/`. `--reprocess` runs extraction and tagging again on documents already loaded. Rows that fail validation go to the `review_queue` table rather than `approval_records`.

## Search API

| Endpoint | What it returns |
|---|---|
| `POST /api/search` | `{query, filters, page, page_size, include_answer}` → `results`, `total`, `answer`, `intent`, `parser`, `stats`, `resolved_filters`, `notices`, `no_match`, `retrieval`, `dataset_version`, `data_as_of` |
| `GET /api/records/{id}` | One record with its raw source cells, page number and source link |
| `GET /api/facets` | Filter values with counts, and the valid controlled values |
| `GET /api/sources` | Source documents with fetch dates and record counts |
| `GET /api/trends` | Aggregated approval trends |
| `GET /api/export.csv` | Filtered CSV export |
| `GET /admin/ingest`, `POST /admin/ingest` | Inspect or start an ingestion run (requires `X-API-Key`) |
| `GET /admin/review`, `POST /admin/review/{id}` | List or mark review items (requires `X-API-Key`) |
| `GET /admin/metrics` | Dataset freshness, review counts, search and LLM metrics (requires `X-API-Key`) |

Filters: `cancer_types`, `product_categories`, `active_ingredients`, `brand_names`, `dosage_forms`, `manufacturers`, `strength`, `approval_year_min`/`max`, `origin`, `is_biosimilar`, `include_supportive`. Values within one filter are OR'ed; filters are AND'ed. Unknown controlled values and reversed year ranges are rejected with a 422 that says why. Brand names and misspellings resolve to the ingredient ("Herceptin" → trastuzumab), and the response says so in `notices`.

Every response carries the disclaimer, in the JSON body and the `X-Disclaimer` header. To check the latency target on a loaded database: `python scripts/bench_search.py`.

### Answers (Phase 3)

1. The configured Groq query model (`GROQ_QUERY_MODEL`) turns the question into filters using the required `set_search_filters` tool. Values outside the controlled lists, and drugs or firms the question does not name, are dropped; UI filters win. If the model is unavailable the words are searched as they are (`parser: "fallback"`).
2. Records are ranked by full-text and vector similarity, fused with Reciprocal Rank Fusion (k = 60), plus boosts for a named ingredient, cancer type or "biosimilar".
3. No match: the fixed no-match message, with no model call. Otherwise the top 20 records (one per ingredient + firm + strength) go to the configured Groq answer model (`GROQ_ANSWER_MODEL`) as `R1…Rn`.
4. Code checks the answer: every `[R#]` must be a record that was sent; drug names, firms, strengths, dates and permission numbers must be in the cited records; no other regulators; no dosing or treatment-choice wording. One retry with the errors, then a template answer built from the records (`generated_by: "fallback"`). The prompt version and model are in `answer`.

Answer validation retries one invalid or incomplete response; provider outages and repeated invalid responses use a deterministic, record-grounded fallback. Questions that ask for dosing or treatment advice get the approval facts plus a refusal, decided by rules as well as by the model.

Embeddings: `python -m ingestion.embeddings` embeds new and changed records (the pipeline does this after each load); `--rebuild` embeds everything again. It needs `pip install -e ".[embeddings]"`.

### Evals

`python evals/run_evals.py retrieval` runs the query gold set (`evals/gold/queries/`) through search. `answers`, `parsing` and `safety` require `GROQ_API_KEY` and call the configured Groq model (answers also run a Groq-backed faithfulness judge and write a 10% sample to `evals/reports/` for a person to check). Configure both token rates from current Groq pricing to enable estimated-cost metrics. The current gold set is written for the fixture dataset (`python -m evals.load_fixture`, into an empty database); a gold set for the real CDSCO data has to be labelled once it is loaded.

## Settings

All settings are environment variables; see [.env.example](.env.example). The API refuses to start if `DATABASE_URL` is missing, and the error names the missing setting without printing any values. Without `GROQ_API_KEY` the API still starts, with AI answers turned off and a deterministic record-based fallback.

The Compose stack includes Redis for shared rate limits, search caching, and operational counters.
The worker schedules enabled full-source ingestion monthly and NSQ ingestion weekly; NSQ remains
disabled in `config/sources.yaml` until its source is configured. Configure `ADMIN_API_KEY` and
`OPS_ALERT_WEBHOOK_URL` to use protected operations and receive alerts. For production, set
`APP_ENV=prod`, `REDIS_URL`, an HTTPS-only `CORS_ORIGINS`, and `TRUSTED_PROXY_COUNT`; follow the
[operations runbook](docs/runbook.md). Production settings reject missing operational secrets.

The nightly LLM evaluation workflow requires the `GROQ_API_KEY` repository secret. The
load-test script reports p95 latency for search and search-with-answer and estimates LLM cost per
1,000 answer requests when `ADMIN_API_KEY` and both current Groq token rates are configured.

## Project layout

```
app/            FastAPI app: settings, models, public/admin APIs, search, guardrails
ingestion/      Pipeline, scheduled jobs, crawl, extract, normalise, tag, store
migrations/     Alembic migrations
config/         Source registry, header maps, oncology dictionary, keyword rules
evals/          Gold sets and the evaluation harness
tests/          Unit and integration tests, PDF fixtures
web/            Next.js OMII frontend and protected operations page
scripts/        Windows task runner, benchmarks, deployment smoke/load tests
docs/           Requirements, design, plan, edge cases, evaluation plan
```

## Licence

No licence has been chosen yet.
