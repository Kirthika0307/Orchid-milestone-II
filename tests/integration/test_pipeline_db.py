"""Pipeline database path against a real PostgreSQL (tasks P1.15, P1.16, P1.21, P1.22).

Runs only when TEST_DATABASE_URL is set, and EMPTIES every table first. Never point
it at a database whose data you want to keep.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from app.core import db
from app.core.config import get_settings
from ingestion import store
from ingestion.pipeline import run_database
from tests.unit.test_pipeline import write_fixture

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL is not set", allow_module_level=True)

TABLES = (
    "record_alerts, record_cancer_types, review_queue, approval_records, nsq_alerts,"
    " source_documents, manufacturers, active_ingredients, dataset_versions"
)


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(config, "head")
    eng = create_engine(TEST_DATABASE_URL)
    with eng.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    yield eng
    eng.dispose()


def _run(tmp_path: Path, *, reprocess: bool = False) -> dict[str, object]:
    fixtures = tmp_path / "fixtures"
    if not fixtures.exists():
        write_fixture(fixtures)
    return run_database(
        config_dir=ROOT / "config",
        fixtures_dir=fixtures,
        storage_dir=tmp_path / "raw",
        source_ids=["ct18_rdna"],
        offline=True,
        reprocess=reprocess,
        today=date(2026, 12, 20),
    ).as_dict()


def _count(engine: Engine, sql: str) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(sql)).scalar_one())


def test_load_records_review_items_and_version(engine: Engine, tmp_path: Path) -> None:
    summary = _run(tmp_path)
    assert summary["failed_sources"] == {} and summary["records"] == 4
    assert _count(engine, "SELECT count(*) FROM approval_records") == 4
    assert _count(engine, "SELECT count(*) FROM approval_records WHERE is_oncology") == 3
    assert _count(engine, "SELECT count(*) FROM review_queue") >= 2
    assert (
        _count(engine, "SELECT count(*) FROM record_cancer_types WHERE cancer_type = 'breast'") == 1
    )
    assert _count(engine, "SELECT count(*) FROM dataset_versions WHERE status = 'published'") == 1
    assert _count(engine, "SELECT count(*) FROM source_documents WHERE status = 'processed'") == 1
    with engine.connect() as conn:
        page, year = conn.execute(
            text("SELECT page_number, approval_year FROM approval_records WHERE product_name = :n"),
            {"n": "Insulin Glargine Injection"},
        ).one()
    assert (page, year) == (2, 2023)


def test_rerun_skips_known_document_and_reprocess_upserts(engine: Engine, tmp_path: Path) -> None:
    _run(tmp_path)
    again = _run(tmp_path)
    assert again["documents_skipped"] == 1 and again["records"] == 0
    reprocessed = _run(tmp_path, reprocess=True)
    assert reprocessed["records"] == 4
    assert _count(engine, "SELECT count(*) FROM approval_records") == 4  # updated, not duplicated


def test_failed_document_is_retried_on_the_next_pipeline_run(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ingestion.pipeline as pipeline
    from ingestion.extract.headers import HeaderMap
    from ingestion.normalise.record import NormaliseContext
    from ingestion.pipeline import DocumentInput, DocumentOutput
    from ingestion.sources import SourceConfig

    original = pipeline.process_document
    first_attempt = True

    def fail_once(
        doc: DocumentInput, source: SourceConfig, header_map: HeaderMap, ctx: NormaliseContext
    ) -> DocumentOutput:
        nonlocal first_attempt
        if first_attempt:
            first_attempt = False
            raise RuntimeError("simulated extraction failure")
        return original(doc, source, header_map, ctx)

    monkeypatch.setattr(pipeline, "process_document", fail_once)
    first = _run(tmp_path)
    second = _run(tmp_path)

    assert first["failed_sources"]
    assert second["failed_sources"] == {}
    assert second["records"] == 4
    assert _count(engine, "SELECT count(*) FROM dataset_versions WHERE status = 'published'") == 1


def test_manual_tags_survive_reprocessing(engine: Engine, tmp_path: Path) -> None:
    _run(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE approval_records SET is_oncology = true, tag_method = 'manual',"
                " tag_rationale = 'reviewer' WHERE product_name = 'Insulin Glargine Injection'"
            )
        )
    _run(tmp_path, reprocess=True)
    with engine.connect() as conn:
        onc, method = conn.execute(
            text(
                "SELECT is_oncology, tag_method FROM approval_records"
                " WHERE product_name = 'Insulin Glargine Injection'"
            )
        ).one()
    assert onc is True and method == "manual"


def test_reprocess_rekeys_a_row_whose_key_changed(engine: Engine, tmp_path: Path) -> None:
    # Adding an ingredient to the dictionary changes a record's key. Reprocessing must
    # rename the stored row, not insert a second copy (seen on the CT-18 reload).
    _run(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE approval_records SET record_key = repeat('0', 40), tag_method = 'manual'"
                " WHERE product_name = 'Insulin Glargine Injection'"
            )
        )
    _run(tmp_path, reprocess=True)
    assert _count(engine, "SELECT count(*) FROM approval_records") == 4
    with engine.connect() as conn:
        key, method = conn.execute(
            text(
                "SELECT record_key, tag_method FROM approval_records"
                " WHERE product_name = 'Insulin Glargine Injection'"
            )
        ).one()
    assert key != "0" * 40 and method == "manual"


def test_second_run_is_refused_while_locked(engine: Engine, tmp_path: Path) -> None:
    from sqlalchemy.orm import Session

    with engine.connect() as conn, Session(bind=conn) as holder:
        store.acquire_lock(holder)
        try:
            with pytest.raises(store.PipelineLocked):
                _run(tmp_path)
        finally:
            store.release_lock(holder)


def test_a_local_document_gets_its_cdsco_address_on_the_next_run(
    engine: Engine, tmp_path: Path
) -> None:
    _run(tmp_path)  # no documents.tsv: the document is stored with a file:// URL
    url = "https://cdsco.gov.in/opencms/resources/x/CT-18%20Approvals.pdf"
    folder = next((tmp_path / "fixtures").iterdir())
    pdf = next(folder.glob("*.pdf"))
    (folder / "documents.tsv").write_text(f"{pdf.name}\t{url}\tCT-18 Approvals\n", encoding="utf-8")
    _run(tmp_path, reprocess=True)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT url, title FROM source_documents")).all()
    assert rows == [(url, "CT-18 Approvals")]
