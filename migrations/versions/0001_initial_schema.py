"""Initial schema: every table in architecture.md section 6.1, plus dataset_versions (task P0.5).

Revision ID: 0001
Revises:
Create Date: 2026-12-20

Safety behaviour:
- Fails fast, before creating anything, if the vector or pg_trgm extension is not
  available on the server (edge case EC-P0-01). PostgreSQL DDL is transactional, so
  a failure later in the migration leaves no partial schema either.
- The downgrade refuses to drop tables that hold data unless it is run with
  `alembic -x force=true downgrade base` (edge case EC-P0-03).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REQUIRED_EXTENSIONS = ("vector", "pg_trgm")

# Dropped in this order on downgrade (children first).
TABLES = (
    "record_alerts",
    "record_cancer_types",
    "review_queue",
    "nsq_alerts",
    "approval_records",
    "active_ingredients",
    "manufacturers",
    "source_documents",
    "dataset_versions",
)

SCHEMA_SQL = (
    """
    CREATE TABLE source_documents (
        id               BIGSERIAL PRIMARY KEY,
        source_id        TEXT NOT NULL,
        url              TEXT NOT NULL,
        title            TEXT,
        period_start     DATE,
        period_end       DATE,
        sha256           CHAR(64) NOT NULL UNIQUE,
        byte_size        BIGINT,
        storage_path     TEXT NOT NULL,
        fetched_at       TIMESTAMPTZ NOT NULL,
        superseded_by    BIGINT REFERENCES source_documents(id),
        status           TEXT NOT NULL DEFAULT 'pending',
        CONSTRAINT ck_source_documents_status
            CHECK (status IN ('pending', 'processed', 'failed'))
    )
    """,
    "CREATE INDEX ix_source_documents_source_id ON source_documents (source_id)",
    """
    CREATE TABLE manufacturers (
        id               BIGSERIAL PRIMARY KEY,
        canonical_name   TEXT NOT NULL UNIQUE,
        aliases          TEXT[] NOT NULL DEFAULT '{}',
        country          TEXT
    )
    """,
    """
    CREATE TABLE active_ingredients (
        id               BIGSERIAL PRIMARY KEY,
        inn              TEXT NOT NULL UNIQUE,
        synonyms         TEXT[] NOT NULL DEFAULT '{}',
        drug_class       TEXT,
        originator_firm  TEXT
    )
    """,
    """
    CREATE TABLE approval_records (
        id                    BIGSERIAL PRIMARY KEY,
        record_key            CHAR(40) NOT NULL UNIQUE,
        source_document_id    BIGINT NOT NULL REFERENCES source_documents(id),
        page_number           INT,
        row_index             INT,
        raw_text              JSONB NOT NULL,

        product_name          TEXT NOT NULL,
        brand_name            TEXT,
        active_ingredient_id  BIGINT REFERENCES active_ingredients(id),
        active_ingredient_raw TEXT,
        indication            TEXT,
        dosage_form           TEXT,
        strength_raw          TEXT,
        strength              JSONB,
        route                 TEXT,
        manufacturer_id       BIGINT REFERENCES manufacturers(id),
        firm_name_raw         TEXT,
        origin                TEXT NOT NULL DEFAULT 'unknown',
        approval_date         DATE,
        approval_year         INT
            GENERATED ALWAYS AS (EXTRACT(YEAR FROM approval_date)::INT) STORED,
        permission_number     TEXT,

        product_category      TEXT,
        is_biosimilar         BOOLEAN NOT NULL DEFAULT false,
        is_originator         BOOLEAN NOT NULL DEFAULT false,
        is_oncology           BOOLEAN NOT NULL DEFAULT false,
        oncology_role         TEXT,
        tag_method            TEXT,
        tag_confidence        REAL,
        tag_rationale         TEXT,

        extraction_method     TEXT,
        extraction_confidence REAL,
        search_text           TEXT NOT NULL,
        search_tsv            TSVECTOR
            GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED,
        embedding             VECTOR(384),
        embedding_model       TEXT,

        created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),

        CONSTRAINT ck_approval_records_origin
            CHECK (origin IN ('imported', 'domestic', 'unknown')),
        CONSTRAINT ck_approval_records_oncology_role
            CHECK (oncology_role IS NULL
                   OR oncology_role IN ('treatment', 'prevention', 'supportive', 'none')),
        CONSTRAINT ck_approval_records_tag_method
            CHECK (tag_method IS NULL OR tag_method IN ('rule', 'llm', 'manual')),
        CONSTRAINT ck_approval_records_extraction_method
            CHECK (extraction_method IS NULL
                   OR extraction_method IN ('pdfplumber', 'camelot', 'ocr', 'html'))
    )
    """,
    "CREATE INDEX ix_approval_records_oncology_year"
    " ON approval_records (is_oncology, approval_year)",
    "CREATE INDEX ix_approval_records_active_ingredient_id"
    " ON approval_records (active_ingredient_id)",
    "CREATE INDEX ix_approval_records_manufacturer_id ON approval_records (manufacturer_id)",
    "CREATE INDEX ix_approval_records_source_document_id"
    " ON approval_records (source_document_id)",
    "CREATE INDEX ix_approval_records_search_tsv ON approval_records USING GIN (search_tsv)",
    "CREATE INDEX ix_approval_records_product_name_trgm"
    " ON approval_records USING GIN (product_name gin_trgm_ops)",
    "CREATE INDEX ix_approval_records_embedding_hnsw"
    " ON approval_records USING HNSW (embedding vector_cosine_ops)",
    """
    CREATE TABLE record_cancer_types (
        record_id    BIGINT REFERENCES approval_records(id) ON DELETE CASCADE,
        cancer_type  TEXT NOT NULL,
        PRIMARY KEY (record_id, cancer_type)
    )
    """,
    """
    CREATE TABLE nsq_alerts (
        id                  BIGSERIAL PRIMARY KEY,
        source_document_id  BIGINT NOT NULL REFERENCES source_documents(id),
        alert_month         DATE NOT NULL,
        product_name_raw    TEXT NOT NULL,
        batch_number        TEXT,
        manufacturer_raw    TEXT,
        reason              TEXT,
        page_number         INT
    )
    """,
    "CREATE INDEX ix_nsq_alerts_source_document_id ON nsq_alerts (source_document_id)",
    """
    CREATE TABLE record_alerts (
        record_id         BIGINT REFERENCES approval_records(id) ON DELETE CASCADE,
        alert_id          BIGINT REFERENCES nsq_alerts(id) ON DELETE CASCADE,
        match_confidence  REAL NOT NULL,
        PRIMARY KEY (record_id, alert_id)
    )
    """,
    """
    CREATE TABLE review_queue (
        id                  BIGSERIAL PRIMARY KEY,
        source_document_id  BIGINT REFERENCES source_documents(id),
        kind                TEXT NOT NULL,
        payload             JSONB NOT NULL,
        reason              TEXT NOT NULL,
        resolved            BOOLEAN NOT NULL DEFAULT false,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT ck_review_queue_kind
            CHECK (kind IN ('extraction', 'tagging', 'nsq_match'))
    )
    """,
    "CREATE INDEX ix_review_queue_unresolved ON review_queue (resolved, kind)",
    """
    CREATE TABLE dataset_versions (
        id               BIGSERIAL PRIMARY KEY,
        run_id           TEXT NOT NULL UNIQUE,
        status           TEXT NOT NULL DEFAULT 'building',
        created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        published_at     TIMESTAMPTZ,
        document_hashes  TEXT[] NOT NULL DEFAULT '{}',
        record_counts    JSONB NOT NULL DEFAULT '{}',
        notes            TEXT,
        CONSTRAINT ck_dataset_versions_status
            CHECK (status IN ('building', 'published', 'failed', 'rolled_back'))
    )
    """,
)


def _require_extensions() -> None:
    if context.is_offline_mode():  # `alembic upgrade --sql` has no server to ask
        return
    available = set(
        op.get_bind()
        .execute(
            sa.text("SELECT name FROM pg_available_extensions WHERE name = ANY(:names)"),
            {"names": list(REQUIRED_EXTENSIONS)},
        )
        .scalars()
    )
    missing = sorted(set(REQUIRED_EXTENSIONS) - available)
    if missing:
        raise RuntimeError(
            "PostgreSQL extension(s) not available on this server: "
            + ", ".join(missing)
            + ". Use the pgvector/pgvector:pg16 image (see docker-compose.yml) "
            "or install the extensions. Nothing was created."
        )


def upgrade() -> None:
    _require_extensions()
    for extension in REQUIRED_EXTENSIONS:
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {extension}")
    for statement in SCHEMA_SQL:
        op.execute(statement)


def downgrade() -> None:
    force = context.get_x_argument(as_dictionary=True).get("force", "").lower() == "true"
    if not force and not context.is_offline_mode():
        has_data = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT EXISTS (SELECT 1 FROM source_documents)"
                    " OR EXISTS (SELECT 1 FROM approval_records)"
                    " OR EXISTS (SELECT 1 FROM dataset_versions)"
                )
            )
            .scalar()
        )
        if has_data:
            raise RuntimeError(
                "Refusing to drop tables that contain data. "
                "To drop them anyway, run: alembic -x force=true downgrade base"
            )
    # Extensions are left installed: other database objects may use them.
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
