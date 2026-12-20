"""Migration tests against a real PostgreSQL + pgvector database (task P0.5).

These DROP AND RECREATE every table, so they only run when TEST_DATABASE_URL is set.
Never point it at a database whose data you want to keep.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.models import Base

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL is not set", allow_module_level=True)

EXPECTED_TABLES = {
    "source_documents",
    "manufacturers",
    "active_ingredients",
    "approval_records",
    "record_cancer_types",
    "nsq_alerts",
    "record_alerts",
    "review_queue",
    "dataset_versions",
}

EXPECTED_INDEXES = {
    "ix_source_documents_source_id",
    "ix_approval_records_oncology_year",
    "ix_approval_records_active_ingredient_id",
    "ix_approval_records_manufacturer_id",
    "ix_approval_records_source_document_id",
    "ix_approval_records_search_tsv",
    "ix_approval_records_product_name_trgm",
    "ix_approval_records_embedding_hnsw",
    "ix_nsq_alerts_source_document_id",
    "ix_review_queue_unresolved",
}

INSERT_DOCUMENT = text(
    "INSERT INTO source_documents (source_id, url, sha256, storage_path, fetched_at)"
    " VALUES ('ct18_rdna', 'https://example.test/a.pdf', :sha, 'data/raw/a.pdf', now())"
    " RETURNING id"
)


def _alembic_config(*x_args: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    # ConfigParser treats % as interpolation, so escape it.
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    cfg.cmd_opts = argparse.Namespace(x=list(x_args))
    return cfg


def _insert_document(conn: Connection, sha: str = "a" * 64) -> int:
    doc_id: int = conn.execute(INSERT_DOCUMENT, {"sha": sha}).scalar_one()
    return doc_id


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    command.downgrade(_alembic_config("force=true"), "base")
    command.upgrade(_alembic_config(), "head")
    eng = create_engine(TEST_DATABASE_URL)
    yield eng
    eng.dispose()


def test_extensions_installed(engine: Engine) -> None:
    with engine.connect() as conn:
        names = set(conn.execute(text("SELECT extname FROM pg_extension")).scalars())
    assert {"vector", "pg_trgm"} <= names


def test_all_tables_exist(engine: Engine) -> None:
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables == EXPECTED_TABLES


def test_all_indexes_exist(engine: Engine) -> None:
    query = text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    with engine.connect() as conn:
        names = set(conn.execute(query).scalars())
    assert names >= EXPECTED_INDEXES


def test_models_match_migrated_schema(engine: Engine) -> None:
    """Every model table and column exists in the database, and nothing extra."""
    inspector = inspect(engine)
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    for name, table in Base.metadata.tables.items():
        db_columns = {c["name"] for c in inspector.get_columns(name)}
        assert db_columns == set(table.columns.keys()), name
        db_indexes = {i["name"] for i in inspector.get_indexes(name)}
        model_indexes = {i.name for i in table.indexes}
        assert model_indexes <= db_indexes, name


def test_generated_columns(engine: Engine) -> None:
    with engine.connect() as conn:
        doc_id = _insert_document(conn)
        row = conn.execute(
            text(
                "INSERT INTO approval_records"
                " (record_key, source_document_id, raw_text, product_name, approval_date,"
                "  search_text)"
                " VALUES (:key, :doc, '{}', 'Trastuzumab for Injection', '2023-05-12',"
                "  'Trastuzumab for Injection breast cancer')"
                " RETURNING approval_year, search_tsv IS NOT NULL, origin"
            ),
            {"key": "k" * 40, "doc": doc_id},
        ).one()
        conn.rollback()
    assert row[0] == 2023
    assert row[1] is True
    assert row[2] == "unknown"


def test_origin_check_constraint(engine: Engine) -> None:
    with engine.connect() as conn:
        doc_id = _insert_document(conn)
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO approval_records"
                    " (record_key, source_document_id, raw_text, product_name, search_text,"
                    "  origin)"
                    " VALUES (:key, :doc, '{}', 'X', 'X', 'somewhere')"
                ),
                {"key": "c" * 40, "doc": doc_id},
            )
        conn.rollback()


def test_upgrade_is_idempotent(engine: Engine) -> None:
    # EC-P0-02: upgrading an up-to-date database changes nothing.
    command.upgrade(_alembic_config(), "head")
    assert set(inspect(engine).get_table_names()) - {"alembic_version"} == EXPECTED_TABLES


def test_downgrade_refuses_when_data_present(engine: Engine) -> None:
    # EC-P0-03: no data loss without an explicit force flag.
    sha = "d" * 64
    with engine.begin() as conn:
        _insert_document(conn, sha=sha)
    try:
        with pytest.raises(RuntimeError, match="Refusing to drop"):
            command.downgrade(_alembic_config(), "base")
        assert "approval_records" in inspect(engine).get_table_names()
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM source_documents WHERE sha256 = :sha"), {"sha": sha})
