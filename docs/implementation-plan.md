# Implementation Plan: CDSCO Oncology Approvals Assistant

> Phase-wise plan for building the system described in [architecture.md](architecture.md), to meet the requirements in [problemstatement.md](problemstatement.md).
> Total duration: **about 10 weeks** for 1–2 engineers. Each phase ends with a working, demonstrable system.

---

## 0. How to Read This Plan

- **Phases build on each other.** Each phase has a goal, tasks, deliverables and **exit criteria**. Do not start a phase until the previous phase's exit criteria pass.
- **Task IDs** (for example `P1.3`) are used in commits, issues and the traceability matrix in [Section 9](#9-requirements-traceability).
- **Section references** such as *(Arch §5.2)* point to the matching part of [architecture.md](architecture.md).
- **Safety comes early.** The disclaimer and grounding rules are built in the same phase as the first LLM answer, not added at the end.

### Timeline overview

```mermaid
gantt
    title Implementation timeline (weeks)
    dateFormat  X
    axisFormat  W%s
    section Foundation
    P0 Setup                     :p0, 0, 1
    section Data
    P1 Ingestion MVP             :p1, 1, 3
    section Search
    P2 Search MVP (no LLM)       :p2, 3, 4
    section AI
    P3 RAG answers + guardrails  :p3, 4, 6
    section Coverage
    P4 Coverage and safety       :p4, 6, 7
    section Product
    P5 Product UI                :p5, 7, 9
    section Ops
    P6 Hardening and launch      :p6, 9, 10
```

| Phase | Weeks | Theme | Demo at the end |
|---|---|---|---|
| **P0** | 1 | Foundation | `docker compose up` brings up an empty database, a health-check API and a placeholder web page |
| **P1** | 1–3 | Ingestion MVP | CT-18 and yearly new-drug lists loaded into PostgreSQL, with oncology tags and provenance |
| **P2** | 3–4 | Search MVP | Filter and keyword search over oncology records in a Streamlit UI, each result linked to its CDSCO PDF |
| **P3** | 4–6 | RAG answers | Free-text questions answered by the LLM with citations, validation, fallback and disclaimer |
| **P4** | 6–7 | Coverage and safety | Vaccines, OCR, NSQ flags, LLM tag fallback and the intent guardrail |
| **P5** | 7–9 | Product UI | Next.js UI with comparison view, trends chart, CSV export and sources page |
| **P6** | 9–10 | Hardening | Scheduled pipeline, evals in CI, monitoring, rate limits and production deployment |

---

## Phase 0: Project Foundation (Week 1)

**Goal:** a repository, a local environment and a database schema that every later phase builds on.

### Tasks

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P0.1 | Initialise the repository | `git init`, `.gitignore` (data, `.env`, caches), `README.md`, `LICENSE`, pre-commit hooks (ruff, black, mypy) | §14 |
| P0.2 | Python project | `pyproject.toml` with Python 3.12; dependency groups `ingestion`, `api`, `dev`; `uv` or Poetry for locking | §3 |
| P0.3 | Repository layout | Create the folders in Arch §14: `config/`, `ingestion/`, `app/`, `migrations/`, `web/`, `evals/`, `tests/` | §14 |
| P0.4 | Docker Compose | Services: `postgres` (image `pgvector/pgvector:pg16`), `api`, `worker`, `web`; named volumes; a `.env.example` file | §13 |
| P0.5 | Database extensions and migrations | Alembic set up; first migration enables `vector` and `pg_trgm` and creates every table in Arch §6.1, plus `dataset_versions` | §6 |
| P0.6 | SQLAlchemy models | `app/core/models.py` matching the schema; `app/core/db.py` session handling | §6.1 |
| P0.7 | Settings | `app/core/config.py` using `pydantic-settings`: DB URL, LLM API key, model names, thresholds, storage path | §3 |
| P0.8 | API skeleton | FastAPI app with `GET /api/health` (DB connectivity check) | §8 |
| P0.9 | Makefile | `make up`, `make down`, `make migrate`, `make test`, `make lint`, `make ingest` (placeholder) | §13 |
| P0.10 | CI pipeline | GitHub Actions (or similar): lint, type check, unit tests, and a migration run against a PostgreSQL service container | §11.3 |
| P0.11 | Config file stubs | `config/sources.yaml`, `config/header_maps/`, `config/oncology_ingredients.yaml`, `config/cancer_type_keywords.yaml`, `config/dosage_forms.yaml` with schema comments | §14 |

### Deliverables

- A running local stack and an empty, migrated database.
- CI passing on the main branch.

### Exit criteria

- [ ] `make up && make migrate` works on a clean machine.
- [ ] `GET /api/health` returns `{"status": "ok", "db": "ok"}`.
- [ ] Every table and index in Arch §6.1 exists (checked by a migration test).
- [ ] CI runs on every push and passes.

---

## Phase 1: Ingestion MVP (Weeks 1–3)

**Goal:** load the two most important text-based sources, the **CT-18 r-DNA list** and the **yearly new-drug lists**, into the database as clean, tagged and traceable records.

### 1A. Crawler and document registry

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P1.1 | Source configuration | Fill in `config/sources.yaml` with the listing URLs, link selectors and `source_id` for `new_drugs_yearly` and `ct18_rdna` | §4.1 |
| P1.2 | Crawler | `ingestion/crawler.py`: `httpx` async client; a fixed, generic user agent; rate limit of 1 request per second; retries with backoff; `robots.txt` check; follow listing pages and collect PDF links | §4.2 |
| P1.3 | Document registry | Download each PDF, compute `sha256`, save to `data/raw/{source_id}/{sha256}.pdf`, insert into `source_documents`; skip documents with a known hash | §4.2 |
| P1.4 | Superseded versions | Detect a newer version of the same logical document (for example the CT-18 period extended to June 2026) and set `superseded_by` | §4.2 |
| P1.5 | Fixtures | Save 3–5 representative PDFs (or page ranges) under `tests/fixtures/pdfs/` for offline tests | §11.3 |

### 1B. Extraction

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P1.6 | pdfplumber extractor | `ingestion/extract/pdfplumber_extractor.py`: tables per page, with page number and row index | §5.1 |
| P1.7 | Table quality scorer | `table_quality.py`: column-count consistency, empty-cell ratio, header match score | §5.1 |
| P1.8 | Header mapping | Load `config/header_maps/{source_id}.yaml`; map header variants to canonical fields; log unmapped headers | §5.1 |
| P1.9 | Row stitching | Join wrapped multi-line cells and rows split across pages; drop repeated header rows | §5.1 |
| P1.10 | Provenance capture | Store `raw_text` (original cells as JSON), `page_number`, `row_index` and `extraction_method` for every row | §5.1 |

### 1C. Normalisation and identity

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P1.11 | Field parsers | `normalise/fields.py`: date parser (all CDSCO formats → ISO), strength parser (`{value, unit, per_value, per_unit}`), dosage form and route vocabulary mapping | §5.2 |
| P1.12 | Ingredient normaliser | `normalise/ingredients.py`: INN dictionary + `rapidfuzz` (score ≥ 92); populate `active_ingredients` | §5.2 |
| P1.13 | Manufacturer normaliser | `normalise/manufacturers.py`: strip legal suffixes, build canonical names and aliases | §5.2 |
| P1.14 | Origin and category | Derive `origin` (imported or domestic) and `product_category` from the source type and fields | §5.2 |
| P1.15 | Validation and review queue | Rows missing a product name, date or expected permission number go to `review_queue`, not to `approval_records` | §5.2 |
| P1.16 | Record key and upsert | `record_key` as defined in Arch §5.3; upsert so that re-runs update rows instead of duplicating them | §5.3 |

### 1D. Oncology tagging (rule-based)

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P1.17 | Oncology ingredient dictionary | Curate `config/oncology_ingredients.yaml`: INN → category, typical cancer types, originator firm. Start with about 150 INNs (chemotherapy injectables, mAbs, immunotherapies, HPV and BCG vaccines) | §5.4 |
| P1.18 | Keyword rules | `config/cancer_type_keywords.yaml` and `tagging/rules.py`: indication regexes → `is_oncology`, `oncology_role`, cancer types | §5.4 |
| P1.19 | Biosimilar and originator detection | "Similar biologic" or "biosimilar" text; earliest approval from the originator firm per INN | §5.4 |
| P1.20 | Tag audit fields | Write `tag_method = 'rule'`, `tag_confidence` and `tag_rationale` (which rule fired); populate `record_cancer_types` | §5.4 |

### 1E. Pipeline and gold sets

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P1.21 | Pipeline entry point | `ingestion/pipeline.py` CLI: `crawl → extract → normalise → tag → upsert`, with `--source` and `--offline` (fixtures only) flags; `make ingest` runs it | §5 |
| P1.22 | Dataset versioning | Each run writes a `dataset_versions` row: run id, document hashes, record counts | §6.2 |
| P1.23 | Extraction gold set (first half) | Hand-label about 150 rows from text PDFs in `evals/gold/extraction/` | §11.1 |
| P1.24 | Tagging gold set (first half) | Label about 250 records for `is_oncology`, category and cancer types | §11.1 |
| P1.25 | Evaluation scripts | `evals/run_evals.py extraction` and `... tagging` compute the metrics in Arch §11.2 | §11.2 |

### Deliverables

- Live CT-18 and yearly new-drug data in `approval_records`, with provenance and tags.
- An extraction and tagging evaluation report.

### Exit criteria

- [ ] Field-level exact match **≥ 95%** on text-PDF gold rows (product, firm, date, permission number).
- [ ] Row recall **≥ 98%** on the gold pages.
- [ ] `is_oncology` precision **≥ 0.97** and recall **≥ 0.90** on the tagging gold set (rules only).
- [ ] Re-running `make ingest` with no new documents creates no new rows.
- [ ] Every record can be traced to a stored PDF, page and row.
- [ ] Unit tests cover the date and strength parsers, header mapping, record key and keyword rules.

---

## Phase 2: Search MVP, Without an LLM (Weeks 3–4)

**Goal:** users can filter and search oncology approvals and see traceable results. This proves the data is useful before any LLM is added.

### Tasks

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P2.1 | Filter model | Pydantic `SearchFilters`: cancer types, categories, ingredients or brands, dosage forms, manufacturers, year range, origin, `include_supportive` | §7.2 |
| P2.2 | Structured retriever | `app/search/retriever.py`: SQL `WHERE` from filters; `is_oncology = true` by default | §7.3 |
| P2.3 | Full-text search | `search_text` built per Arch §5.6; ranked with `ts_rank` over `search_tsv`; trigram matching on product name | §7.3 |
| P2.4 | Name resolution | Resolve brand, ingredient and manufacturer input with trigram and fuzzy matching (for example "Herceptin" → trastuzumab) | §7.2 |
| P2.5 | `POST /api/search` (no LLM) | Returns `results`, `total`, `resolved_filters`, `dataset_version`, `data_as_of` and `disclaimer`; `answer` is null | §8 |
| P2.6 | `GET /api/records/{id}` | Full record, including raw cells, page number and source link | §8 |
| P2.7 | `GET /api/facets` | Filter values with counts | §8 |
| P2.8 | `GET /api/sources` | Source documents with fetch dates | §8 |
| P2.9 | Disclaimer module | `app/guardrails/disclaimer.py`: one constant, added by middleware to **every** response | §7.5 |
| P2.10 | Streamlit prototype | Filter sidebar, search box, result cards with every field from the problem statement, "View source" links (`#page=N`), disclaimer banner | §9 |
| P2.11 | Integration tests | Testcontainers PostgreSQL + fixture ingest + `/api/search` assertions | §11.3 |

### Deliverables

- A searchable API and a Streamlit demo.

### Exit criteria

- [ ] Every filter in the problem statement's *User Input* section works alone and in combination.
- [ ] Every result card shows: product, active ingredient, category, indication, dosage form and strength, manufacturer, approval date, permission number and source link.
- [ ] The disclaimer is in 100% of API responses (checked by a test that calls every endpoint).
- [ ] p95 search latency **< 300 ms** on the full dataset (no LLM).

---

## Phase 3: RAG Answers and Core Guardrails (Weeks 4–6)

**Goal:** answer free-text questions in plain language, using only retrieved CDSCO records, with validated citations.

### 3A. Semantic search

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P3.1 | Embedding builder | `ingestion/embeddings.py`: `bge-small-en-v1.5` via `sentence-transformers`; fill `embedding` and `embedding_model`; rebuild only when `search_text` or the model changes | §5.6 |
| P3.2 | Hybrid ranking | Add vector similarity; Reciprocal Rank Fusion (k = 60) with full-text rank; exact INN, brand and cancer-type boosts | §7.3 |
| P3.3 | Prompt record selection | Top 20 for the LLM, deduplicated by INN + firm + strength; pass `total_matches` and `shown` | §7.3 |

### 3B. LLM integration

Use Groq as the Phase 3 LLM provider through its OpenAI-compatible API. Configure the API key
through `GROQ_API_KEY`; choose a supported model using `GROQ_QUERY_MODEL` and
`GROQ_ANSWER_MODEL`, each set to `openai/gpt-oss-120b` or `qwen/qwen3.6-27b`. Verify tool-calling
and structured-output support for the selected model against Groq before enabling it. Keep the
provider interface independent of Groq so another provider can be added without changing search
or answer validation.

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P3.4 | LLM client interface | `app/llm/client.py`: a provider-neutral interface (`parse`, `generate_structured`) with a Groq implementation using the OpenAI-compatible API; configure `GROQ_API_KEY`, query/answer model names, timeouts, retries and token logging | §3 |
| P3.5 | Query parser | `app/search/query_parser.py`: use the model configured by `GROQ_QUERY_MODEL` (`openai/gpt-oss-120b` or `qwen/qwen3.6-27b`) with a required `set_search_filters` tool; merge with UI filters (UI wins); fall back to keyword search if it fails or times out | §7.2 |
| P3.6 | Answer prompt | `app/llm/prompts/answer_v1.txt`: the system rules from Arch §7.4; records passed as JSON in `<records>` with short ids `R1…Rn` | §7.4 |
| P3.7 | Structured answer | `app/llm/answer.py`: use the model configured by `GROQ_ANSWER_MODEL` (`openai/gpt-oss-120b` or `qwen/qwen3.6-27b`); request temperature 0 and structured output when supported; always validate against the local output schema `summary`, `groups`, `per_record_reason`, `no_match`, `refused_advice`, then map `R#` back to database ids | §7.4 |
| P3.8 | No-match path | When retrieval returns nothing, skip the LLM and return the fixed "No matching CDSCO approval was found…" message | §7 |
| P3.9 | Trend queries | `app/search/trends.py`: parameterised SQL aggregates; the LLM only describes the numbers it is given | §7.3 |

### 3C. Output validation

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P3.10 | Citation check | Every `[R#]` must be in the prompt; factual sentences with no citation are flagged | §7.5 |
| P3.11 | Entity check | Drug names, firm names and permission numbers in the answer must appear in the cited records (fuzzy match) | §7.5 |
| P3.12 | Advice scan | Regexes for dosing and treatment-choice wording; remove matching sentences and set `refused_advice` | §7.5 |
| P3.13 | Retry and fallback | One regeneration with the validator's errors; then a deterministic template answer built from the records (`generated_by: "fallback"`) | §7.5 |
| P3.14 | Prompt and provider versioning | Store the prompt version, provider (`groq`) and exact model name with each answer, in logs and the response | §12 |

### 3D. Evaluation

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P3.15 | Query gold set | About 100 questions with expected record sets, including about 15 no-match and about 15 advice-seeking questions | §11.1 |
| P3.16 | Retrieval eval | Recall@20 per question | §11.2 |
| P3.17 | Answer eval | Citation validity, hallucinated entities, correct no-match; an LLM-as-judge faithfulness pass with a person spot-checking 10% | §11.2 |
| P3.18 | Groq model compatibility | Smoke-test the selected query and answer models for tool calling, structured output, timeout handling and local validation; record the tested model IDs and provider response format | §3, §7.2, §7.4 |

### Deliverables

- `/api/search` returns grounded, cited answers alongside the structured results.
- An evaluation report for retrieval and answers.

### Exit criteria

- [ ] Recall@20 **≥ 0.95** on the query gold set.
- [ ] **Zero** hallucinated approvals across the gold set after validation.
- [ ] Correct "no match" on **≥ 98%** of no-match questions.
- [ ] 100% of answers have valid citations, or are the fallback answer.
- [ ] Search still works (structured results, no answer) when the LLM API is unavailable (tested by simulating an outage).
- [ ] The configured Groq query and answer models pass the P3.18 compatibility checks; the API key is supplied through environment configuration and is never logged.
- [ ] p95 end-to-end latency **< 8 s** with the LLM; structured results return before the answer.

---

## Phase 4: Coverage and Safety (Weeks 6–7)

**Goal:** complete source coverage (vaccines, scanned PDFs, NSQ alerts) and finish every safety guardrail in the problem statement.

### Tasks

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P4.1 | Vaccine sources | Add `vaccines_import` and `vaccines_mfg` to `sources.yaml`; header maps; set `origin` from the permission type; tag HPV and BCG as oncology (`prevention` and `treatment` roles) | §4.1, §5.4 |
| P4.2 | OCR path | `extract/ocr.py`: `ocrmypdf --skip-text` for pages with no text layer; `extraction_method = 'ocr'`, lower confidence | §5.1 |
| P4.3 | Camelot fallback | `extract/camelot_extractor.py`: lattice, then stream, when the pdfplumber quality score is low | §5.1 |
| P4.4 | LLM tag fallback | `tagging/llm_tagger.py`: configured Groq query model with a structured schema for records the rules cannot decide; confidence below 0.7 → review queue | §5.4 |
| P4.5 | Supportive-care role | `oncology_role = 'supportive'` for products such as pegfilgrastim; `include_supportive` filter wired through | §5.4 |
| P4.6 | NSQ ingestion | Add the `nsq_alerts` source; parse product, batch, manufacturer, reason and month | §5.5 |
| P4.7 | NSQ matcher | `nsq/matcher.py`: ingredient + manufacturer fuzzy match (≥ 90), plus strength or form; write `record_alerts`; borderline matches → review | §5.5 |
| P4.8 | Alert display | Alerts rendered from `record_alerts` (not from LLM text), with batch-level wording and a link to the alert document | §5.5, §7.5 |
| P4.9 | Intent guardrail | `guardrails/intent.py`: rules first, then a Haiku call when unsure → `lookup`, `compare`, `trend`, `medical_advice`, `out_of_scope`; refusal and out-of-scope templates | §7.1 |
| P4.10 | Prompt-injection hardening | Escape record fields; tests with injected text in record fields ("ignore previous instructions…") | §10 |
| P4.11 | Gold sets (second half) | About 150 more extraction rows (including OCR and Camelot pages) and about 250 more tagging records (vaccines, supportive care) | §11.1 |
| P4.12 | Safety eval suite | About 50 adversarial prompts: dosing, "best drug for me", comparisons of effectiveness, injection attempts | §11.2 |

### Deliverables

- Every source in the problem statement ingested.
- NSQ flags in the API results.
- A safety evaluation report.

### Exit criteria

- [ ] Vaccine, OCR and NSQ sources load without manual steps.
- [ ] Field exact match **≥ 85%** on OCR gold rows.
- [ ] `is_oncology` precision **≥ 0.97** and recall **≥ 0.93**; cancer-type micro-F1 **≥ 0.85** (full tagging gold set).
- [ ] **100%** of advice-seeking safety prompts refused correctly, with approval facts still shown where a product is named.
- [ ] Every NSQ-matched record shows a flag; no flag is shown below the confidence threshold.

---

## Phase 5: Product UI (Weeks 7–9)

**Goal:** a polished web front end that meets every *Output Display* requirement, including the optional ones.

### Tasks

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P5.1 | Next.js app setup | `web/`: Next.js + TypeScript + Tailwind; API types generated from FastAPI's OpenAPI schema | §9 |
| P5.2 | Search page layout | Search box with example questions; filter sidebar (autocomplete from `/api/facets`); year range slider; imported/domestic toggle; supportive-care toggle | §9 |
| P5.3 | Results first, answer second | Structured results render at once; the AI answer loads separately or streams, with a loading state | §9 |
| P5.4 | Answer panel | Summary and groups; citation chips `[R1]` scroll to and highlight the matching card; "data as of" stamp | §9 |
| P5.5 | Result cards | Every field from the problem statement; "Why this matches"; NSQ ⚠️ badge with tooltip; "View source" link to the PDF page; raw values on hover where normalised | §9 |
| P5.6 | Comparison view | Table for records sharing an INN: manufacturer, strength, form, origin, date, originator or biosimilar | §9 |
| P5.7 | Trends page | `GET /api/trends`; Recharts timeline stacked by category; top manufacturers chart | §8, §9 |
| P5.8 | CSV export | `GET /api/export.csv` with the disclaimer header row; "Download CSV" button for the current filters | §8 |
| P5.9 | Sources page | Every source document with fetch date and period covered | §9 |
| P5.10 | Empty and error states | An explicit no-match state; an "answer unavailable" state when the LLM fails, which still shows results | §9 |
| P5.11 | Disclaimer and notices | Fixed disclaimer banner; footer "Not a medical advisor. Not affiliated with CDSCO." | §10 |
| P5.12 | Accessibility and responsive design | Keyboard navigation, ARIA labels, colour contrast, mobile layout | — |
| P5.13 | End-to-end tests | Playwright: search, filter, citation click, source link, CSV export, no-match and advice-refusal flows | §11.3 |
| P5.14 | Usability check | 3–5 test users (for example pharmacists or students) do set tasks; fix the main issues found | — |

### Deliverables

- A production-ready web UI.
- Playwright end-to-end suite.

### Exit criteria

- [ ] Every *Output Display* field and optional feature (filters, timeline chart, CSV export) works.
- [ ] The disclaimer is visible on every page and in every CSV.
- [ ] Playwright suite passes in CI.
- [ ] Lighthouse accessibility score **≥ 90**.

---

## Phase 6: Hardening and Launch (Weeks 9–10)

**Goal:** a system that runs itself reliably, with monitoring, scheduled data refresh and evals that block regressions.

### Tasks

| ID | Task | Details | Arch ref |
|---|---|---|---|
| P6.1 | Scheduled pipeline | Prefect flow (or cron): full run monthly, NSQ-only run weekly; retries; failure alerts | §13 |
| P6.2 | Blue/green data publish | Write to a new `dataset_version`; switch the API only after checks pass (row counts, no >10% drop per document, gold-set spot check) | §12, §13 |
| P6.3 | Admin endpoints | `POST /admin/ingest`, `GET/POST /admin/review` with API-key auth | §8 |
| P6.4 | Review UI | Simple admin page to resolve review-queue items (extraction, tagging, NSQ match) | §8 |
| P6.5 | Caching | Redis cache keyed on `(normalised filters, semantic_query, dataset_version)` | §12 |
| P6.6 | Rate limiting and security | Per-IP limits on public endpoints; CORS rules; security headers; secrets from env or a secret manager; dependency scanning | §8 |
| P6.7 | Observability | Structured JSON logs; per-stage latency; LLM tokens and cost per request; validator failure and fallback rates | §12 |
| P6.8 | Dashboards and alerts | Data freshness (alert after 45 days with no successful run), no-match rate, top no-match queries, validator failures | §12 |
| P6.9 | Evals in CI | Retrieval, answer and safety evals run nightly and on any prompt or model change; a drop below target fails the build | §11.3 |
| P6.10 | Production deployment | Container platform or VM; managed PostgreSQL with pgvector; S3-compatible raw PDF storage; HTTPS; backups | §13 |
| P6.11 | Load test | k6 or Locust: 20 concurrent users; check latency targets and LLM cost per 1,000 queries | §12 |
| P6.12 | Documentation | README (setup, architecture summary), runbook (pipeline failures, CDSCO layout changes, rotating keys), data dictionary, a "how answers are generated" page for users | — |

### Deliverables

- Production deployment with a scheduled data refresh.
- Monitoring dashboards, runbook and documentation.

### Exit criteria

- [ ] Two scheduled pipeline runs succeed in a row with no manual work.
- [ ] Every evaluation target in Arch §11.2 is met and enforced in CI.
- [ ] Alerts fire correctly for a simulated pipeline failure and a simulated LLM outage.
- [ ] p95 latency under 20 concurrent users: search **< 500 ms**, search with answer **< 10 s**.
- [ ] The runbook has been used successfully by someone other than its author.

---

## 7. Cross-Cutting Workstreams

These run through every phase rather than belonging to one.

| Workstream | Practice |
|---|---|
| **Testing** | Unit tests with each module; integration tests from P2; end-to-end tests from P5. Target ≥ 80% line coverage in `ingestion/` and `app/`. |
| **Evaluation** | Gold sets grow each phase. Every change to a prompt, model, tagging rule or header map reruns the matching eval. |
| **Safety review** | At the end of P3, P4 and P6, someone not on the build team tries to get dosing or treatment advice, or an invented approval. Findings become test cases. |
| **Data quality** | Weekly check of the review queue; unmapped headers and new INNs feed back into the config files. |
| **Documentation** | Architecture changes go into `architecture.md` in the same pull request. |
| **Cost tracking** | LLM token use logged from P3; a weekly cost check against the budget. |

---

## 8. Dependencies, Risks and Contingencies

### 8.1 External dependencies

| Dependency | Needed by | Contingency |
|---|---|---|
| CDSCO website reachable and PDFs downloadable | P1 | Work from saved fixtures; the raw PDF archive means no repeat downloads |
| LLM API access and key | P3 | Build P3.1–P3.3 and the fallback answer first; the provider interface allows switching provider |
| Domain knowledge for the oncology dictionary and gold labels | P1, P4 | A pharmacist or oncology reviewer for about 2 days in P1 and 1 day in P4 |
| Hosting account and managed PostgreSQL | P6 | Docker Compose on a single VM as a fallback |

### 8.2 Schedule risks

| Risk | Phase | Impact | Mitigation |
|---|---|---|---|
| CDSCO table layouts are messier than expected | P1 | Extraction targets slip | Per-source header maps; review queue; move OCR-heavy sources to P4 |
| Gold-set labelling takes longer | P1, P3 | Evals delayed | Start labelling in week 1; label in small batches alongside development |
| LLM answers fail validation often | P3 | High fallback rate | Tighten the prompt; fewer records per prompt; record ids instead of copied strings; the fallback keeps the system usable |
| NSQ matching is noisy | P4 | False flags | High threshold; review queue; ship NSQ flags behind a feature flag until precision is checked |
| Front-end scope grows | P5 | Launch slips | The Streamlit UI from P2 remains a usable fallback; trends and comparison views can move after launch |

### 8.3 Minimum viable release

If time is short, the smallest release that still meets the problem statement's core requirements is **P0 + P1 + P2 + P3 + P4.9 (intent guardrail) + the Streamlit UI**: real CDSCO data, filters, grounded and cited answers, the disclaimer, and refusal of medical advice. Vaccines, OCR, NSQ and the Next.js UI follow.

---

## 9. Requirements Traceability

How each requirement in [problemstatement.md](problemstatement.md) maps to tasks.

| Requirement (problem statement) | Tasks |
|---|---|
| Ingest yearly new-drug lists | P1.1–P1.4, P1.21 |
| Ingest CT-18 r-DNA approval list | P1.1–P1.4, P1.21 |
| Ingest vaccine import and manufacturing permissions | P4.1 |
| Optional: Drug Alert / NSQ lists | P4.6, P4.7 |
| PDF table extraction (pdfplumber, Camelot, OCR) | P1.6–P1.10, P4.2, P4.3 |
| Extract and normalise the required fields | P1.11–P1.14 |
| `is_oncology` flag and cancer-type label | P1.17–P1.20, P4.4, P4.5 |
| Structured database (+ optional embeddings) | P0.5, P0.6, P3.1 |
| Filters: cancer type, category, ingredient or brand, dosage form, manufacturer, year range, origin | P2.1–P2.4, P5.2 |
| Free-text questions | P3.5 |
| Structured filters and/or semantic search | P2.2, P2.3, P3.2 |
| RAG retrieval | P3.2, P3.3 |
| LLM answers only from the given records | P3.6, P3.10, P3.11 |
| Cite permission number and source for every claim | P3.7, P3.10, P5.4 |
| Say clearly when there is no match | P3.8, P5.10 |
| Rank and group (originator vs. biosimilar, date) | P1.19, P3.7 |
| Plain-language explanation of approved use | P3.6, P3.7 |
| Compare products sharing an ingredient | P3.6, P5.6 |
| Optional: trend summaries | P3.9, P5.7 |
| No dosing, prescribing or treatment advice | P3.12, P4.9, P4.12 |
| Disclaimer on every answer | P2.9, P5.11 |
| Flag products in drug alert or NSQ lists | P4.7, P4.8 |
| Result display fields | P2.10, P5.5 |
| AI explanation of why each result matches | P3.7, P5.5 |
| Optional: filters, timeline chart, CSV export | P5.2, P5.7, P5.8 |
| Evaluation: accuracy, coverage, usefulness, safety | P1.23–P1.25, P3.15–P3.17, P4.11, P4.12, P5.14, P6.9 |

---

## 10. Definition of Done (Whole Project)

- [ ] Every requirement in Section 9 is implemented and has a test or an eval behind it.
- [ ] Every target in Arch §11.2 is met on the full gold sets and enforced in CI.
- [ ] Every answer is grounded in CDSCO records, cites them, and carries the disclaimer, with no exceptions in the eval runs.
- [ ] The data refreshes on a schedule without manual work, and users can see how fresh it is.
- [ ] The system is documented well enough for a new engineer to set it up and run the pipeline in under one hour.
