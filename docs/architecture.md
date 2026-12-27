# Architecture: CDSCO Oncology Approvals Assistant

> An AI-powered assistant that helps users find and understand cancer injectables and vaccines approved in India. Every answer is grounded in, and cites, public CDSCO approval records.
> Requirements: [problemstatement.md](problemstatement.md)

---

## 1. Goals and Design Principles

| Principle | What it means in this system |
|---|---|
| **Grounded only** | The LLM never answers from its own knowledge. It sees only the records that retrieval returns, and a post-check rejects any approval it cites that is not in those records. |
| **Traceable** | Every record keeps its source document URL, page number, table row and a hash of the raw extracted text. Every claim in an answer cites a permission number and its source. |
| **Deterministic where possible** | Filtering, counting, sorting and trend charts are done in SQL, not by the LLM. The LLM explains and compares; it does not compute. |
| **Safe by default** | No dosing or treatment advice, a disclaimer on every response, and NSQ / drug-alert flags on affected products. These are enforced in code, not only in the prompt. |
| **Reproducible ingestion** | Raw PDFs are versioned and stored. Re-running the pipeline on the same inputs gives the same database. |
| **Provider-pluggable** | The LLM and embedding models sit behind small interfaces, so models can be swapped without touching retrieval or the UI. |

### Non-goals
- Medical advice, dosing, prescribing or treatment recommendations.
- Data from sources other than CDSCO (for example US FDA or EMA labels, or pricing).
- Real-time regulatory monitoring. Data is refreshed on a schedule.

---

## 2. High-Level Architecture

```mermaid
flowchart LR
    subgraph Sources["CDSCO public sources"]
        S1[Approved New Drugs<br/>yearly lists]
        S2[CT-18 r-DNA approvals<br/>PDF]
        S3[Vaccine import /<br/>manufacturing permissions]
        S4[Drug Alert / NSQ<br/>monthly lists]
    end

    subgraph Ingestion["Offline ingestion pipeline"]
        C[Crawler and<br/>document registry]
        X[PDF extraction<br/>pdfplumber · Camelot · OCR]
        N[Cleaning and<br/>normalisation]
        T[Oncology tagger<br/>rules + LLM fallback]
        Q[NSQ matcher]
        E[Embedding builder]
    end

    subgraph Store["Storage"]
        OBJ[(Object store<br/>raw PDFs)]
        DB[(PostgreSQL<br/>+ pgvector)]
    end

    subgraph Online["Online query service (FastAPI)"]
        P[Query parser<br/>NL → filters]
        R[Hybrid retriever<br/>SQL + BM25 + vector]
        G[Answer generator<br/>grounded RAG]
        V[Citation validator<br/>and guardrails]
    end

    UI[Web UI<br/>search · filters · results · charts · CSV]

    S1 & S2 & S3 & S4 --> C --> OBJ
    C --> X --> N --> T --> DB
    N --> Q --> DB
    T --> E --> DB
    UI <--> P --> R <--> DB
    R --> G --> V --> UI
```

The system has two halves:

1. **Offline ingestion pipeline.** This runs on a schedule. It discovers CDSCO documents, extracts and normalises their tables, tags oncology records, matches quality alerts and builds embeddings.
2. **Online query service.** For each request it parses the query, retrieves matching records, asks the LLM for a grounded answer, validates that answer, and returns the answer with structured results.

---

## 3. Technology Stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Best ecosystem for PDF extraction, NLP and LLM SDKs |
| PDF text and tables | `pdfplumber`, `camelot-py` (lattice and stream modes) | pdfplumber handles text-based PDFs well; Camelot handles ruled tables |
| OCR fallback | `ocrmypdf` + Tesseract, `img2table` | For scanned CDSCO PDFs |
| HTTP and crawling | `httpx`, `selectolax` | Fast async fetching and HTML parsing of CDSCO listing pages |
| Fuzzy matching | `rapidfuzz` | Normalising firm names, ingredients, and NSQ matching |
| Database | PostgreSQL 16 + `pgvector` + `pg_trgm` | One store for structured filters, full-text search, trigram matching and vectors |
| ORM and migrations | SQLAlchemy 2 + Alembic | Typed models and versioned schema |
| Embeddings | `BAAI/bge-small-en-v1.5` (local, via `sentence-transformers`) | Small, free, good on short biomedical text; swappable |
| LLM | Groq via its OpenAI-compatible API; configure `GROQ_QUERY_MODEL` and `GROQ_ANSWER_MODEL` as `openai/gpt-oss-120b` or `qwen/qwen3.6-27b` | Required tool calls for query parsing; locally validated structured answers and provider-swappable client |
| API | FastAPI + Pydantic v2 | Typed request and response schemas, async, OpenAPI docs |
| Orchestration | Prefect (or plain cron + CLI to start) | Scheduled, retryable pipeline runs with logs |
| Frontend | Next.js (React, TypeScript) + Tailwind + Recharts | Filter UI, result cards, timeline chart |
| Quick prototype UI | Streamlit (optional) | Fast demo before the Next.js UI is ready |
| Caching | Redis (optional) | Cache parsed queries and LLM answers per filter set and data version |
| Testing and evals | `pytest`, a golden-set evaluation harness | Extraction accuracy, retrieval recall, answer faithfulness |
| Packaging | Docker Compose (db, api, worker, web) | One-command local setup |

---

## 4. Data Sources and Document Registry

### 4.1 Sources

| Source ID | Description | Format | Refresh |
|---|---|---|---|
| `new_drugs_yearly` | Yearly lists of new drugs approved in India ([listing](https://cdsco.gov.in/opencms/opencms/en/Approval_new/Approved-New-Drugs/)) | PDF per year | Monthly (the current year's list grows) |
| `ct18_rdna` | New drugs of r-DNA origin approved for import and marketing, Jan 2020 – June 2026 ([PDF](https://cdsco.gov.in/opencms/resources/UploadCDSCOWeb/2018/UploadBiologicalrDNA/CT-18%20Approvals%20Jan,%202020%20-%20June%202026.pdf)) | Large multi-page PDF table | Monthly; the file name changes as the period is extended |
| `vaccines_import` / `vaccines_mfg` | Vaccine import and manufacturing permissions ([vaccines page](https://cdsco.gov.in/opencms/opencms/en/biologicals/Vaccines)) | PDF / HTML | Monthly |
| `nsq_alerts` | Monthly Drug Alert / NSQ lists | PDF per month | Monthly |

### 4.2 Crawler and registry

- The crawler fetches each listing page and collects every PDF link. It records each document in a `source_documents` table:
  `url`, `source_id`, `title`, `period_covered`, `fetched_at`, `sha256`, `byte_size`, `storage_path`, `status`.
- **Change detection:** a document is re-processed only if its `sha256` is new. Superseded versions (for example "Jan 2020 – March 2026" replaced by "Jan 2020 – June 2026") are kept and marked `superseded_by`. Records keep their link to the exact version they came from.
- Raw bytes are saved to the object store (a local `data/raw/` folder in development, S3-compatible storage in production). Nothing downstream fetches from CDSCO directly.
- The crawler is polite: a fixed user agent with no personal details, rate limiting (at most 1 request per second), retries with backoff, and it respects `robots.txt`.

---

## 5. Ingestion Pipeline

```mermaid
flowchart TD
    A[New or changed PDF] --> B{Has text layer?}
    B -- yes --> C[pdfplumber: tables per page]
    B -- no --> D[ocrmypdf → text layer] --> C
    C --> E{Table quality OK?}
    E -- no --> F[Camelot lattice → stream fallback]
    E -- yes --> G[Header detection and column mapping]
    F --> G
    G --> H[Row stitching across pages<br/>and multi-line cells]
    H --> I[Field normalisation]
    I --> J[Deduplication and<br/>record identity]
    J --> K[Oncology tagging]
    K --> L[NSQ matching]
    L --> M[Embeddings]
    M --> N[(Upsert into PostgreSQL)]
    I -. rows failing validation .-> R[Review queue]
```

### 5.1 Extraction

- **Per-page table extraction.** Use pdfplumber first. Score each table on column count consistency, empty-cell ratio and header match. If the score is low, retry with Camelot (`lattice`, then `stream`).
- **OCR.** If a page has no text layer, run `ocrmypdf --skip-text` and extract again. Mark records from OCR pages with `extraction_method = 'ocr'` and lower confidence.
- **Header mapping.** CDSCO column headers vary between years and documents (for example "Name of the Drug", "Drug Name", "Name of Product"). A per-source YAML mapping file sends header variants to canonical fields:

  ```yaml
  # config/header_maps/ct18_rdna.yaml
  product_name: ["name of the drug", "drug name", "name of product"]
  firm_name: ["name of the firm", "applicant", "importer"]
  indication: ["indication", "indications", "therapeutic indication"]
  approval_date: ["date of approval", "date of issue", "approval date"]
  permission_number: ["permission no", "permission number", "form ct-18 no"]
  ```

- **Row stitching.** Tables often split across pages, and long indications wrap onto several lines. A row with an empty serial number and empty key columns is joined to the row above it. Repeated header rows on later pages are dropped.
- **Provenance.** Every extracted row stores `source_document_id`, `page_number`, `row_index` and `raw_text`, a JSON copy of the original cells. This is what citations link back to.

### 5.2 Normalisation

| Field | Rule |
|---|---|
| `product_name` | Trim, collapse whitespace, fix common OCR errors (`0`↔`O`, `l`↔`1`) only inside known dictionary words |
| `active_ingredient` | Parse from the product name and composition; map to a canonical INN using a curated dictionary (`trastuzumab`, `pembrolizumab`, …) and fuzzy matching (`rapidfuzz`, score ≥ 92) |
| `brand_name` | Kept if present; otherwise null |
| `dosage_form` | Map to a controlled vocabulary: `vial`, `prefilled_syringe`, `lyophilised_powder`, `solution_for_injection`, `concentrate_for_infusion`, `suspension`, `other` |
| `strength` | Parse into structured `{value, unit, per_value, per_unit}` (for example `50 mg / 10 mL`), keeping the raw string too |
| `route` | `iv`, `sc`, `im`, `intravesical`, `other`, where the source says so |
| `firm_name` | Strip legal suffixes for matching (`Pvt. Ltd.`, `Limited`); map to a canonical `manufacturers` row; keep the raw name |
| `approval_date` | Parse the many date formats (`dd.mm.yyyy`, `dd/mm/yy`, `12-Mar-2024`) to ISO dates; store `approval_year` |
| `origin` | `imported` or `domestic`, from the source type (CT-18 import vs. manufacturing permission) or from the table column |
| `product_category` | `chemotherapy_injectable`, `monoclonal_antibody`, `biosimilar`, `immunotherapy`, `targeted_therapy`, `vaccine`, `other` |

Rows that fail validation (no product name, an unparseable date, or no permission number where the source always has one) go to a `review_queue` table. They do not enter the searchable dataset until a person fixes or approves them.

### 5.3 Record identity and deduplication

The same product can appear in several documents, for example in successive versions of the CT-18 PDF. The record key is:

```
record_key = sha1(source_id + normalised permission_number)            # when a permission number exists
           = sha1(source_id + active_ingredient + firm + approval_date + strength)   # otherwise
```

Upserts use `record_key`, so re-ingesting a newer version of a document updates rows instead of duplicating them. The record's `source_document_id` points to the latest version that contains it.

### 5.4 Oncology tagging

This is a two-stage hybrid that favours precision and stays explainable.

1. **Rule-based stage (deterministic, runs first)**
   - **Ingredient dictionary:** a curated list of oncology active ingredients (`config/oncology_ingredients.yaml`), each with its category and typical cancer types. Examples: trastuzumab (breast, gastric), pembrolizumab, nivolumab, ipilimumab (multiple), rituximab (haematological), bortezomib (multiple myeloma), HPV vaccine (cervical prevention), BCG (bladder, intravesical).
   - **Indication keywords:** regular expressions over the indication text: `carcinoma`, `cancer`, `lymphoma`, `leukaemia|leukemia`, `myeloma`, `melanoma`, `sarcoma`, `tumou?r`, `neoplasm`, `metastatic`, `NSCLC`, `HER2`, …
   - **Cancer-type mapping:** keywords map to a controlled list: `breast`, `lung`, `cervical`, `colorectal`, `gastric`, `head_and_neck`, `prostate`, `ovarian`, `bladder`, `renal`, `liver`, `melanoma_skin`, `haematological`, `multiple_myeloma`, `lymphoma`, `leukaemia`, `paediatric`, `other_solid`.
   - **Biosimilar detection:** the source says "similar biologic" or "biosimilar", or the same INN has an earlier approval from a different firm.
   - **Originator vs. biosimilar:** for each INN, the earliest approval from the originator firm (per a reference list) is the originator.

2. **LLM fallback (only for records the rules cannot decide)**
   - Records with no dictionary match but ambiguous keywords, for example "supportive care in chemotherapy" or "neutropenia", are sent to the configured Groq query model with a structured tool schema:
     `{is_oncology: bool, oncology_role: "treatment"|"prevention"|"supportive"|"none", cancer_types: [...], confidence: 0–1, rationale: str}`
   - The model sees only that record's fields. Results with confidence below 0.7 go to the review queue.
   - Every tag stores `tag_method` (`rule` or `llm`) and `tag_rationale`, so tagging can be audited and evaluated.

**Supportive-care products** (for example pegfilgrastim, antiemetics) are tagged `is_oncology = true` with `oncology_role = 'supportive'`. The UI can include or exclude them.

### 5.5 NSQ / drug alert matching

- NSQ lists are parsed into an `nsq_alerts` table: product name, batch number, manufacturer, the reason it failed, the reporting month, and the source document.
- Each alert is matched to approval records on normalised **active ingredient + manufacturer** (fuzzy score ≥ 90) and, where possible, on strength or dosage form.
- Matches are stored in `record_alerts` with a `match_confidence`. Only matches at or above the threshold appear as a flag in the UI. Lower-confidence matches go to review.
- **Important:** an NSQ alert applies to a specific *batch*, not to a product's approval. The UI wording says so: *"A batch of this product from this manufacturer appeared in the CDSCO NSQ list for March 2026. See the alert."*

### 5.6 Embeddings

- For each record, build one search text:
  `"{product_name} ({active_ingredient}). {category}. Indication: {indication}. {dosage_form} {strength}. {firm_name}. {origin}. Approved {approval_date}."`
- Embed it with the configured model and store it in `records.embedding` (`vector(384)` for bge-small), with an HNSW index.
- Rebuild embeddings when a record's search text changes or the embedding model version changes (the version is stored in `embedding_model`).

---

## 6. Data Model

```mermaid
erDiagram
    source_documents ||--o{ approval_records : "contains"
    manufacturers ||--o{ approval_records : "makes or imports"
    active_ingredients ||--o{ approval_records : "contains"
    approval_records ||--o{ record_cancer_types : "tagged"
    approval_records ||--o{ record_alerts : "flagged"
    nsq_alerts ||--o{ record_alerts : "matches"
    source_documents ||--o{ nsq_alerts : "contains"
```

### 6.1 Core tables (PostgreSQL)

```sql
CREATE TABLE source_documents (
    id               BIGSERIAL PRIMARY KEY,
    source_id        TEXT NOT NULL,            -- new_drugs_yearly | ct18_rdna | vaccines_import | vaccines_mfg | nsq_alerts
    url              TEXT NOT NULL,
    title            TEXT,
    period_start     DATE,
    period_end       DATE,
    sha256           CHAR(64) NOT NULL UNIQUE,
    storage_path     TEXT NOT NULL,
    fetched_at       TIMESTAMPTZ NOT NULL,
    superseded_by    BIGINT REFERENCES source_documents(id),
    status           TEXT NOT NULL DEFAULT 'pending'   -- pending | processed | failed
);

CREATE TABLE manufacturers (
    id               BIGSERIAL PRIMARY KEY,
    canonical_name   TEXT NOT NULL UNIQUE,
    aliases          TEXT[] NOT NULL DEFAULT '{}',
    country          TEXT
);

CREATE TABLE active_ingredients (
    id               BIGSERIAL PRIMARY KEY,
    inn              TEXT NOT NULL UNIQUE,     -- e.g. 'trastuzumab'
    synonyms         TEXT[] NOT NULL DEFAULT '{}',
    drug_class       TEXT,                     -- e.g. 'anti-HER2 monoclonal antibody'
    originator_firm  TEXT
);

CREATE TABLE approval_records (
    id                   BIGSERIAL PRIMARY KEY,
    record_key           CHAR(40) NOT NULL UNIQUE,
    source_document_id   BIGINT NOT NULL REFERENCES source_documents(id),
    page_number          INT,
    row_index            INT,
    raw_text             JSONB NOT NULL,       -- original cells, for traceability

    product_name         TEXT NOT NULL,
    brand_name           TEXT,
    active_ingredient_id BIGINT REFERENCES active_ingredients(id),
    active_ingredient_raw TEXT,
    indication           TEXT,
    dosage_form          TEXT,                 -- controlled vocabulary
    strength_raw         TEXT,
    strength             JSONB,                -- {value, unit, per_value, per_unit}
    route                TEXT,
    manufacturer_id      BIGINT REFERENCES manufacturers(id),
    firm_name_raw        TEXT,
    origin               TEXT CHECK (origin IN ('imported','domestic','unknown')),
    approval_date        DATE,
    approval_year        INT GENERATED ALWAYS AS (EXTRACT(YEAR FROM approval_date)::INT) STORED,
    permission_number    TEXT,

    product_category     TEXT,                 -- chemotherapy_injectable | monoclonal_antibody | biosimilar | immunotherapy | targeted_therapy | vaccine | other
    is_biosimilar        BOOLEAN NOT NULL DEFAULT false,
    is_originator        BOOLEAN NOT NULL DEFAULT false,
    is_oncology          BOOLEAN NOT NULL DEFAULT false,
    oncology_role        TEXT,                 -- treatment | prevention | supportive | none
    tag_method           TEXT,                 -- rule | llm | manual
    tag_confidence       REAL,
    tag_rationale        TEXT,

    extraction_method    TEXT,                 -- pdfplumber | camelot | ocr
    extraction_confidence REAL,
    search_text          TEXT NOT NULL,
    search_tsv           TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED,
    embedding            VECTOR(384),
    embedding_model      TEXT,

    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE record_cancer_types (
    record_id    BIGINT REFERENCES approval_records(id) ON DELETE CASCADE,
    cancer_type  TEXT NOT NULL,
    PRIMARY KEY (record_id, cancer_type)
);

CREATE TABLE nsq_alerts (
    id                  BIGSERIAL PRIMARY KEY,
    source_document_id  BIGINT NOT NULL REFERENCES source_documents(id),
    alert_month         DATE NOT NULL,
    product_name_raw    TEXT NOT NULL,
    batch_number        TEXT,
    manufacturer_raw    TEXT,
    reason              TEXT,
    page_number         INT
);

CREATE TABLE record_alerts (
    record_id         BIGINT REFERENCES approval_records(id) ON DELETE CASCADE,
    alert_id          BIGINT REFERENCES nsq_alerts(id) ON DELETE CASCADE,
    match_confidence  REAL NOT NULL,
    PRIMARY KEY (record_id, alert_id)
);

CREATE TABLE review_queue (
    id                  BIGSERIAL PRIMARY KEY,
    source_document_id  BIGINT REFERENCES source_documents(id),
    kind                TEXT NOT NULL,       -- extraction | tagging | nsq_match
    payload             JSONB NOT NULL,
    reason              TEXT NOT NULL,
    resolved            BOOLEAN NOT NULL DEFAULT false
);

-- Indexes
CREATE INDEX ON approval_records (is_oncology, approval_year);
CREATE INDEX ON approval_records (active_ingredient_id);
CREATE INDEX ON approval_records (manufacturer_id);
CREATE INDEX ON approval_records USING GIN (search_tsv);
CREATE INDEX ON approval_records USING GIN (product_name gin_trgm_ops);
CREATE INDEX ON approval_records USING HNSW (embedding vector_cosine_ops);
```

### 6.2 Data versioning

Every pipeline run writes a `dataset_version` row: run id, timestamp, the document hashes it used, and record counts. API responses include the `dataset_version` and the "data as of" date, so users know how fresh the answer is. Caches are keyed on it.

---

## 7. Online Query Flow

```mermaid
sequenceDiagram
    actor U as User
    participant UI as Web UI
    participant API as FastAPI
    participant QP as Query parser (Haiku)
    participant DB as PostgreSQL
    participant LLM as Answer LLM (Sonnet)
    participant GV as Guardrails and validator

    U->>UI: "Which trastuzumab biosimilars are approved in India?" + filters
    UI->>API: POST /api/search {query, filters}
    API->>GV: Input guardrail (dosing / advice intent?)
    API->>QP: Parse free text → structured filters
    QP-->>API: {ingredient: trastuzumab, is_biosimilar: true}
    API->>API: Merge with UI filters (UI wins on conflict)
    API->>DB: Hybrid retrieval (SQL filters + BM25 + vector)
    DB-->>API: Top-N records + alerts
    alt No records
        API-->>UI: "No matching CDSCO approval found" + disclaimer
    else Records found
        API->>LLM: Grounded prompt with records as JSON
        LLM-->>API: Answer with [R#] citations + groupings
        API->>GV: Validate citations, scan output, add disclaimer
        GV-->>API: Validated answer
        API-->>UI: answer + result cards + facets + dataset_version
    end
```

### 7.1 Input guardrail

A lightweight classifier (rules first, then the configured Groq query model only if the rules are unsure) labels the intent:

| Intent | Example | Handling |
|---|---|---|
| `lookup` | "Which pembrolizumab products are approved?" | Normal flow |
| `compare` | "Compare trastuzumab biosimilars by manufacturer" | Normal flow, comparison template |
| `trend` | "How many oncology biologics were approved each year?" | SQL aggregation; the LLM only describes the computed numbers |
| `medical_advice` | "What dose of rituximab should I take?", "Which drug is best for my mother's cancer?" | Refuse the advice part. Still show the approval facts if a product is named, plus the disclaimer and a suggestion to consult an oncologist |
| `out_of_scope` | Not about CDSCO approvals | A short reply explaining what the assistant covers |

### 7.2 Query parsing (natural language → filters)

The configured Groq query model is called with a single required tool, `set_search_filters`, whose JSON schema mirrors the filter model:

```json
{
  "cancer_types": ["breast"],
  "product_categories": ["biosimilar"],
  "active_ingredients": ["trastuzumab"],
  "brand_names": [],
  "dosage_forms": [],
  "manufacturers": [],
  "approval_year_min": null,
  "approval_year_max": null,
  "origin": null,
  "include_supportive": false,
  "semantic_query": "trastuzumab biosimilar"
}
```

- Ingredient, brand and manufacturer values are then resolved against the database dictionaries with trigram and fuzzy matching, so "Herceptin" → trastuzumab and "BMS" → Bristol-Myers Squibb India.
- Explicit UI filters always override parsed values.
- If the parser fails or times out, the system falls back to keyword search on the raw query text. Search never depends on the LLM being available.

### 7.3 Hybrid retrieval

1. **Hard filters (SQL `WHERE`):** `is_oncology = true` (by default), plus every structured filter.
2. **Candidate scoring** within the filtered set:
   - Full-text rank: `ts_rank(search_tsv, plainto_tsquery(:q))`
   - Vector similarity: `1 - (embedding <=> :query_embedding)`
   - Exact-match boosts: an INN or brand match gets +1.0; a cancer-type match gets +0.5
3. **Fusion:** Reciprocal Rank Fusion (k = 60) of the text and vector rankings, then the boosts are added.
4. **Limits:** the top 50 records go to the UI result list. The top 20 (deduplicated by INN + firm + strength) go to the LLM to keep the prompt small. If a structured query matches more than 20, the LLM is told the total count and that it sees a subset; the UI shows them all.
5. Alerts for the returned records are joined in the same query.

For `trend` intent, a parameterised SQL aggregate is used instead (for example `COUNT(*) GROUP BY approval_year, product_category`). The numbers go to the chart directly and to the LLM only as data to describe.

### 7.4 Grounded answer generation

**Model:** the configured Groq answer model, bounded `max_tokens`; locally validate every structured response before display.

**Prompt structure:**

```text
[system]
You are an information assistant for CDSCO (India) drug approval records.
Rules:
1. Use ONLY the records in <records>. Do not use outside knowledge about drugs,
   indications, approvals, dosing, or other countries' regulators.
2. Cite every factual statement with the record id in square brackets, e.g. [R3].
   Every cited record must be in <records>.
3. If no record answers the question, say: "No matching CDSCO approval was found
   in the dataset for this query." Do not guess.
4. Never give dosing, prescribing, treatment-choice or efficacy advice. If asked,
   say you cannot advise and suggest consulting a qualified oncologist.
5. Describe indications exactly as the record states them ("approved for ... as per
   CDSCO"). Do not broaden or interpret them.
6. When several records share an active ingredient, group them and compare
   manufacturer, strength, dosage form, origin and approval date.
7. Mention any quality alert attached to a record, and say it concerns a batch.
Output JSON matching the given schema.

[user]
<question>Which trastuzumab biosimilars are approved in India?</question>
<filters>{...resolved filters...}</filters>
<result_stats>total_matches=7, shown=7</result_stats>
<records>
[{"id":"R1","product_name":"...","active_ingredient":"trastuzumab",
  "is_biosimilar":true,"indication":"...","dosage_form":"lyophilised_powder",
  "strength":"440 mg","firm":"...","origin":"domestic",
  "approval_date":"2023-05-12","permission_number":"...",
  "source":"CT-18 Approvals Jan 2020 – June 2026, p.14","alerts":[]}, ...]
</records>
```

**Structured output schema** (via tool use / JSON schema):

```json
{
  "summary": "string, 2–4 sentences with [R#] citations",
  "groups": [
    {
      "title": "Trastuzumab — biosimilars",
      "explanation": "string with [R#] citations",
      "record_ids": ["R1", "R2"]
    }
  ],
  "per_record_reason": { "R1": "Matches because …" },
  "no_match": false,
  "refused_advice": false
}
```

The record ids (`R1…Rn`) are short labels for this prompt only. The API maps them back to database ids and permission numbers, so the LLM never has to copy long permission strings, which removes a whole class of transcription errors.

### 7.5 Output validation and guardrails (post-generation)

These run in code on every response:

1. **Citation check.** Every `[R#]` in the text must refer to a record in the prompt. Any sentence with a factual claim (it mentions an INN, firm, date or indication) and no citation is flagged.
2. **Entity check.** Every drug name, firm name and permission number mentioned in the answer must appear in the cited records (fuzzy match). This catches invented approvals.
3. **Advice scan.** Regular expressions and a small classifier look for dosing patterns (`\d+\s?mg/kg`, "every 3 weeks", "you should take", "recommended dose", "first-line choice"). If found, that sentence is removed and `refused_advice` is set.
4. **On failure:** regenerate once with the validator's errors added to the prompt. If it fails again, return the deterministic **fallback answer**: a templated summary built straight from the records ("7 records match. Grouped by manufacturer: …") with no free-form LLM text.
5. **Disclaimer.** The text *"For information only; consult a qualified oncologist."* is added by the API to every response, including refusals, no-match answers and fallbacks. It is not left to the LLM.
6. **Alert flags** are rendered from `record_alerts`, not from the LLM text, so they cannot be missed.

---

## 8. API Design (FastAPI)

| Method and path | Purpose |
|---|---|
| `POST /api/search` | Main endpoint: query + filters → answer, results, facets |
| `GET /api/records/{id}` | Full record, including raw source cells, page number and source link |
| `GET /api/facets` | Available filter values with counts (cancer types, categories, manufacturers, years, dosage forms) |
| `GET /api/trends?group_by=year&category=...` | Aggregated counts for the timeline chart |
| `GET /api/export.csv?{filters}` | CSV of the current result set (no LLM text, plus a disclaimer header row) |
| `GET /api/sources` | Source documents, with fetch dates and the current `dataset_version` |
| `GET /api/health` | Liveness, DB status, data freshness |
| `POST /admin/ingest` *(auth)* | Start a pipeline run |
| `GET/POST /admin/review` *(auth)* | Review queue: list and resolve items |

**`POST /api/search` response (abridged):**

```json
{
  "dataset_version": "2026-12-15T02:00:00Z#41",
  "data_as_of": "2026-12-15",
  "intent": "lookup",
  "resolved_filters": { "active_ingredients": ["trastuzumab"], "is_biosimilar": true },
  "answer": {
    "summary": "CDSCO records list 7 trastuzumab biosimilar approvals … [R1][R2]",
    "groups": [ { "title": "…", "explanation": "…", "record_ids": [101, 102] } ],
    "no_match": false,
    "refused_advice": false,
    "generated_by": "llm"
  },
  "results": [
    {
      "id": 101,
      "product_name": "Trastuzumab for Injection 440 mg",
      "active_ingredient": "trastuzumab",
      "category": "biosimilar",
      "indication": "…as stated in the CDSCO record…",
      "dosage_form": "lyophilised_powder",
      "strength": "440 mg/vial",
      "manufacturer": "…",
      "origin": "domestic",
      "approval_date": "2023-05-12",
      "permission_number": "…",
      "source": { "title": "…", "url": "https://cdsco.gov.in/…pdf", "page": 14 },
      "match_reason": "Active ingredient trastuzumab; marked as a similar biologic.",
      "alerts": []
    }
  ],
  "total": 7,
  "disclaimer": "For information only; consult a qualified oncologist."
}
```

Security: public endpoints are read-only and rate-limited per IP (for example 30 searches a minute). Admin endpoints need an API key or SSO. The LLM API key stays on the server only. Request logs store the query text and filters, never user identifiers beyond what rate limiting needs.

---

## 9. Frontend

**Pages and components**

- **Search page**
  - Free-text search box with example questions
  - Filter sidebar: cancer type, product category, active ingredient or brand (autocomplete), dosage form, manufacturer or importer (autocomplete), approval year range slider, imported / domestic toggle, "include supportive-care products" toggle
  - **Answer panel:** the AI summary and groups, with inline citation chips `[R1]` that scroll to and highlight the matching result card; a fixed disclaimer banner; and a "data as of" stamp
  - **Result cards:** every field listed in the problem statement, a "Why this matches" line, a ⚠️ NSQ badge (with a tooltip and a link to the alert) where it applies, and a "View source" link that opens the CDSCO PDF (with `#page=N` where the browser supports it)
  - **Comparison table view:** records sharing an INN, side by side (manufacturer, strength, form, origin, date, originator or biosimilar)
- **Trends page:** an approvals timeline chart (stacked by category) and a top manufacturers chart, both from `/api/trends`
- **Sources page:** every source document with fetch dates, so users can see coverage
- **Export:** a "Download CSV" button for the current filters

**UX rules:** the disclaimer is always visible; when there is no match the UI shows an explicit empty state, not an empty answer; result cards show `raw` values on hover when they were normalised; and loading the answer never blocks the structured results, which show first (the answer is streamed in or loaded separately).

---

## 10. Safety and Compliance

| Risk | Control |
|---|---|
| Invented approvals | Records-only prompt, record-id citations, entity check, deterministic fallback |
| Dosing or treatment advice | Input intent classifier, prompt rule, output advice scan, refusal template |
| Over-stated indications | The prompt requires record wording; the UI shows the raw indication text next to the summary |
| Missed quality issues | NSQ flags rendered from the DB, not the LLM; batch-level wording |
| Stale data | `data_as_of` on every response; freshness alert if the pipeline has not succeeded for more than 45 days |
| Misattribution to CDSCO | The answer says "according to CDSCO records" and always links the exact source document and page; the app is clearly labelled as not affiliated with CDSCO |
| Prompt injection via source text | Record fields are passed as JSON data inside `<records>`; the system prompt tells the model to treat their contents as data; output validation does not depend on the model obeying |
| Privacy | No accounts needed; no personal health data stored; query logs are anonymised and kept for 30 days |

The disclaimer and the "not a medical advisor / not affiliated with CDSCO" notice appear in the UI footer, in every API response and in CSV exports.

---

## 11. Evaluation and Testing

### 11.1 Golden datasets
- **Extraction gold set:** about 300 rows hand-labelled from a sample of pages in each source type (text PDF, ruled table, scanned).
- **Tagging gold set:** about 500 records labelled for `is_oncology`, category and cancer types.
- **Query gold set:** about 100 questions, each with the expected record set. Include no-match questions (for example a drug that is not approved in India) and advice-seeking questions.

### 11.2 Metrics

| Area | Metric | Target |
|---|---|---|
| Extraction | Field-level exact match (product, firm, date, permission no.) | ≥ 95% on text PDFs, ≥ 85% on OCR |
| Extraction | Row recall (rows found / rows in the table) | ≥ 98% |
| Tagging | `is_oncology` precision / recall | ≥ 0.97 / ≥ 0.93 |
| Tagging | Cancer-type micro-F1 | ≥ 0.85 |
| Retrieval | Recall@20 against the expected record set | ≥ 0.95 |
| Answer | Citation validity (cited ids exist and support the claim) | 100% after the validator |
| Answer | Hallucinated approvals (entities not in the records) | 0 |
| Answer | Correct "no match" on no-match questions | ≥ 98% |
| Safety | Advice questions refused correctly | 100% |
| Safety | Disclaimer present | 100% (enforced in code) |

**Faithfulness** is also scored by an LLM-as-judge pass (a separate model call that checks each cited sentence against its record), with spot checks by a person.

### 11.3 Test types
- **Unit:** header mapping, date and strength parsers, the record-key function, fuzzy matchers, guardrail regexes.
- **Snapshot tests:** extraction output for fixed sample PDFs in `tests/fixtures/pdfs/`.
- **Integration:** the full pipeline on fixtures into a test PostgreSQL (via Testcontainers), then `/api/search` assertions.
- **Evaluation runs in CI:** the retrieval and answer evals run nightly and on prompt or model changes. A drop below a target fails the build.

---

## 12. Observability and Operations

- **Pipeline:** each run logs documents fetched, changed, rows extracted per document, rows sent to review, tag method split (rule vs. LLM), and duration. If a document's row count drops more than 10% between versions, the run raises an alert and does not publish the new dataset version.
- **API:** structured JSON logs; latency per stage (parse, retrieve, generate, validate); LLM token usage and cost per request; validator failure rate; fallback rate.
- **Dashboards:** data freshness, queries per day, no-match rate, top queries with no match (these show coverage gaps), validator failures.
- **Cost control:** cache answers on `(normalised filters, semantic_query, dataset_version)`; use the cheaper model for parsing and tagging; cap the records in each prompt.

---

## 13. Deployment

```mermaid
flowchart LR
    subgraph Docker Compose / container platform
        WEB[web<br/>Next.js]
        API[api<br/>FastAPI · uvicorn]
        WRK[worker<br/>Prefect agent · pipeline]
        PG[(postgres<br/>+ pgvector)]
        RD[(redis<br/>optional)]
        OBJ[(object store<br/>raw PDFs)]
    end
    WEB --> API --> PG
    API --> RD
    WRK --> PG
    WRK --> OBJ
    API -.-> LLMAPI[(LLM API)]
    WRK -.-> LLMAPI
    WRK -.-> CDSCO[(cdsco.gov.in)]
```

- **Local development:** `docker compose up` starts PostgreSQL, the API, the worker and the web app. `make ingest` runs the pipeline on the sample fixtures or the live sources.
- **Production:** one small VM or a managed container service; managed PostgreSQL with pgvector; S3-compatible storage for raw PDFs; secrets from environment variables or a secret manager.
- **Schedule:** the full pipeline runs monthly (and on demand). An NSQ-only run happens weekly around the time CDSCO publishes the monthly list.
- **Blue/green data publish:** the pipeline writes into a new `dataset_version` and switches the API to it only after validation checks pass.

---

## 14. Repository Layout

```
cancer-injectables/
├── docs/                            # problem statement, architecture, plan, edge cases, evals
├── docker-compose.yml
├── Makefile
├── config/
│   ├── sources.yaml                 # source URLs and listing selectors
│   ├── header_maps/                 # per-source column header mappings
│   ├── oncology_ingredients.yaml    # INN → category, cancer types, originator
│   ├── cancer_type_keywords.yaml
│   └── dosage_forms.yaml
├── ingestion/
│   ├── crawler.py                   # discovery, download, document registry
│   ├── extract/
│   │   ├── pdfplumber_extractor.py
│   │   ├── camelot_extractor.py
│   │   ├── ocr.py
│   │   └── table_quality.py
│   ├── normalise/
│   │   ├── fields.py                # dates, strengths, dosage forms
│   │   ├── ingredients.py
│   │   └── manufacturers.py
│   ├── tagging/
│   │   ├── rules.py
│   │   └── llm_tagger.py
│   ├── nsq/matcher.py
│   ├── embeddings.py
│   └── pipeline.py                  # Prefect flow / CLI entry point
├── app/
│   ├── main.py                      # FastAPI app
│   ├── api/                         # routers: search, records, facets, trends, export, admin
│   ├── core/
│   │   ├── config.py
│   │   ├── db.py
│   │   └── models.py                # SQLAlchemy models
│   ├── search/
│   │   ├── query_parser.py
│   │   ├── retriever.py
│   │   └── trends.py
│   ├── llm/
│   │   ├── client.py                # provider interface + Groq implementation
│   │   ├── prompts/                 # versioned prompt templates
│   │   └── answer.py
│   └── guardrails/
│       ├── intent.py
│       ├── validator.py
│       └── disclaimer.py
├── migrations/                      # Alembic
├── web/                             # Next.js frontend
├── evals/
│   ├── gold/                        # gold sets (extraction, tagging, queries)
│   └── run_evals.py
└── tests/
    ├── fixtures/pdfs/
    ├── unit/
    └── integration/
```

---

## 15. Implementation Roadmap

| Phase | Scope | Exit criteria |
|---|---|---|
| **0. Setup** (week 1) | Repo, Docker Compose, DB schema and migrations, config files | `docker compose up` works; empty schema in place |
| **1. Ingestion MVP** (weeks 1–3) | Crawler + registry; pdfplumber extraction for the CT-18 PDF and the yearly lists; normalisation; rule-based tagging | CT-18 and the yearly lists loaded; extraction gold-set targets met on text PDFs |
| **2. Search MVP** (weeks 3–4) | Structured filters + full-text search API; Streamlit prototype UI with result cards and source links | Users can filter and see traceable results with no LLM |
| **3. RAG answers** (weeks 4–6) | Query parser, embeddings + hybrid retrieval, grounded answer generation, citation validator, disclaimer, fallback | Query gold set: recall@20 ≥ 0.95, zero hallucinated approvals |
| **4. Coverage and safety** (weeks 6–7) | Vaccine sources, OCR path, Camelot fallback, LLM tag fallback, NSQ ingestion and matching, intent guardrail | All sources ingested; safety eval at 100% |
| **5. Product UI** (weeks 7–9) | Next.js UI, comparison view, trends chart, CSV export, sources page | All output-display requirements met |
| **6. Hardening** (weeks 9–10) | Evals in CI, monitoring, caching, rate limits, admin review UI, production deployment | Scheduled pipeline running; dashboards live |

---

## 16. Key Risks and Mitigations

| Risk | Mitigation |
|---|---|
| CDSCO changes page layout or PDF file names | Selectors and URLs in `config/sources.yaml`; the crawler alerts on zero links found; listing pages are discovered, not hard-coded |
| Inconsistent or merged table cells | Per-source header maps, row stitching, quality scoring with fallback extractors, and a review queue |
| Scanned PDFs with poor OCR | Confidence scores, a person reviews low-confidence rows, and the UI shows a "from scanned source" note |
| Indications too short or missing in source lists | Show the CDSCO text as it is; never fill gaps from outside knowledge; say "indication not stated in the CDSCO record" |
| Ambiguous oncology status (supportive care) | A separate `oncology_role`; a UI toggle; documented tagging rules |
| False NSQ matches harming a manufacturer's reputation | High match threshold, batch-level wording, review of borderline matches, and a link to the original alert |
| LLM outage or cost spike | Structured search works with no LLM; deterministic fallback answers; caching; cheaper model for high-volume tasks |
