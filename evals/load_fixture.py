"""Load the fixture dataset that gold/queries/fixture_v1.jsonl was written for.

    python -m evals.load_fixture

Run it against an EMPTY database (DATABASE_URL): it ingests the small fixture CT-18 PDF
(the same one the integration tests use) and embeds the records.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_engine
from evals.query_eval import FIXTURE_TODAY
from ingestion.embeddings import embed_records, try_load_embedder
from ingestion.pipeline import run_database
from tests.unit.test_pipeline import write_fixture

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        write_fixture(Path(tmp) / "fixtures")
        summary = run_database(
            config_dir=ROOT / "config",
            fixtures_dir=Path(tmp) / "fixtures",
            storage_dir=Path(tmp) / "raw",
            source_ids=["ct18_rdna"],
            offline=True,
            reprocess=False,
            today=FIXTURE_TODAY,
        )
    print(summary.as_dict())
    settings = get_settings()
    embedder = try_load_embedder(
        settings.embedding_backend, settings.embedding_model, settings.embedding_dim
    )
    if embedder:
        with Session(bind=get_engine()) as session:
            print(f"embedded {embed_records(session, embedder)} record(s) with {embedder.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
