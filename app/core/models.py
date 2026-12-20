"""SQLAlchemy models (task P0.6), matching architecture.md §6.1.

The schema is created by the Alembic migration in migrations/versions/. These
models must stay in step with it; tests/integration/test_migrations.py checks that
every table and column here exists in the migrated database.

Small additions to architecture.md §6.1:
- source_documents.byte_size (listed in architecture.md §4.2)
- named CHECK constraints for controlled values
- approval_records.origin is NOT NULL with default 'unknown' (edge case EC-P1C-25)
- review_queue.created_at
- the dataset_versions table (architecture.md §6.2, task P0.5)
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CHAR,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBEDDING_DIM = 384

ORIGINS = ("imported", "domestic", "unknown")
ONCOLOGY_ROLES = ("treatment", "prevention", "supportive", "none")
TAG_METHODS = ("rule", "llm", "manual")
EXTRACTION_METHODS = ("pdfplumber", "camelot", "ocr", "html")
DOCUMENT_STATUSES = ("pending", "processed", "failed")
REVIEW_KINDS = ("extraction", "tagging", "nsq_match")
DATASET_STATUSES = ("building", "published", "failed", "rolled_back")


def _in(column: str, values: tuple[str, ...], nullable: bool = False) -> str:
    allowed = ", ".join(f"'{v}'" for v in values)
    check = f"{column} IN ({allowed})"
    return f"{column} IS NULL OR {check}" if nullable else check


class Base(DeclarativeBase):
    pass


class SourceDocument(Base):
    __tablename__ = "source_documents"
    __table_args__ = (
        CheckConstraint(_in("status", DOCUMENT_STATUSES), name="ck_source_documents_status"),
        Index("ix_source_documents_source_id", "source_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    sha256: Mapped[str] = mapped_column(CHAR(64), unique=True)
    byte_size: Mapped[int | None] = mapped_column(BigInteger)
    storage_path: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    superseded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("source_documents.id"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))


class Manufacturer(Base):
    __tablename__ = "manufacturers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(Text, unique=True)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    country: Mapped[str | None] = mapped_column(Text)


class ActiveIngredient(Base):
    __tablename__ = "active_ingredients"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    inn: Mapped[str] = mapped_column(Text, unique=True)
    synonyms: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    drug_class: Mapped[str | None] = mapped_column(Text)
    originator_firm: Mapped[str | None] = mapped_column(Text)


class ApprovalRecord(Base):
    __tablename__ = "approval_records"
    __table_args__ = (
        CheckConstraint(_in("origin", ORIGINS), name="ck_approval_records_origin"),
        CheckConstraint(
            _in("oncology_role", ONCOLOGY_ROLES, nullable=True),
            name="ck_approval_records_oncology_role",
        ),
        CheckConstraint(
            _in("tag_method", TAG_METHODS, nullable=True), name="ck_approval_records_tag_method"
        ),
        CheckConstraint(
            _in("extraction_method", EXTRACTION_METHODS, nullable=True),
            name="ck_approval_records_extraction_method",
        ),
        Index("ix_approval_records_oncology_year", "is_oncology", "approval_year"),
        Index("ix_approval_records_active_ingredient_id", "active_ingredient_id"),
        Index("ix_approval_records_manufacturer_id", "manufacturer_id"),
        Index("ix_approval_records_source_document_id", "source_document_id"),
        Index("ix_approval_records_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_approval_records_product_name_trgm",
            "product_name",
            postgresql_using="gin",
            postgresql_ops={"product_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_approval_records_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    record_key: Mapped[str] = mapped_column(CHAR(40), unique=True)
    source_document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("source_documents.id"))
    page_number: Mapped[int | None] = mapped_column(Integer)
    row_index: Mapped[int | None] = mapped_column(Integer)
    raw_text: Mapped[dict[str, Any]] = mapped_column(JSONB)

    product_name: Mapped[str] = mapped_column(Text)
    brand_name: Mapped[str | None] = mapped_column(Text)
    active_ingredient_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("active_ingredients.id")
    )
    active_ingredient_raw: Mapped[str | None] = mapped_column(Text)
    indication: Mapped[str | None] = mapped_column(Text)
    dosage_form: Mapped[str | None] = mapped_column(Text)
    strength_raw: Mapped[str | None] = mapped_column(Text)
    # A list of {value, unit, per_value, per_unit, text}: one cell can hold several.
    strength: Mapped[Any] = mapped_column(JSONB, nullable=True)
    route: Mapped[str | None] = mapped_column(Text)
    manufacturer_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("manufacturers.id"))
    firm_name_raw: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text, server_default=text("'unknown'"))
    approval_date: Mapped[date | None] = mapped_column(Date)
    approval_year: Mapped[int | None] = mapped_column(
        Integer, Computed("EXTRACT(YEAR FROM approval_date)::INT", persisted=True)
    )
    permission_number: Mapped[str | None] = mapped_column(Text)

    product_category: Mapped[str | None] = mapped_column(Text)
    is_biosimilar: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_originator: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_oncology: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    oncology_role: Mapped[str | None] = mapped_column(Text)
    tag_method: Mapped[str | None] = mapped_column(Text)
    tag_confidence: Mapped[float | None] = mapped_column(REAL)
    tag_rationale: Mapped[str | None] = mapped_column(Text)

    extraction_method: Mapped[str | None] = mapped_column(Text)
    extraction_confidence: Mapped[float | None] = mapped_column(REAL)
    search_text: Mapped[str] = mapped_column(Text)
    search_tsv: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', search_text)", persisted=True)
    )
    embedding: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), onupdate=text("now()")
    )


class RecordCancerType(Base):
    __tablename__ = "record_cancer_types"

    record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("approval_records.id", ondelete="CASCADE"), primary_key=True
    )
    cancer_type: Mapped[str] = mapped_column(Text, primary_key=True)


class NsqAlert(Base):
    __tablename__ = "nsq_alerts"
    __table_args__ = (Index("ix_nsq_alerts_source_document_id", "source_document_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_document_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("source_documents.id"))
    alert_month: Mapped[date] = mapped_column(Date)
    product_name_raw: Mapped[str] = mapped_column(Text)
    batch_number: Mapped[str | None] = mapped_column(Text)
    manufacturer_raw: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    page_number: Mapped[int | None] = mapped_column(Integer)


class RecordAlert(Base):
    __tablename__ = "record_alerts"

    record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("approval_records.id", ondelete="CASCADE"), primary_key=True
    )
    alert_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("nsq_alerts.id", ondelete="CASCADE"), primary_key=True
    )
    match_confidence: Mapped[float] = mapped_column(REAL)


class ReviewQueueItem(Base):
    __tablename__ = "review_queue"
    __table_args__ = (
        CheckConstraint(_in("kind", REVIEW_KINDS), name="ck_review_queue_kind"),
        Index("ix_review_queue_unresolved", "resolved", "kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_document_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("source_documents.id")
    )
    kind: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    resolved: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        CheckConstraint(_in("status", DATASET_STATUSES), name="ck_dataset_versions_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'building'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_hashes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    record_counts: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    notes: Mapped[str | None] = mapped_column(Text)
