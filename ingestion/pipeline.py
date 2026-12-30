"""Ingestion pipeline entry point (task P1.21).

    python -m ingestion.pipeline [--source ID ...] [--offline] [--dry-run OUT.jsonl] [--reprocess]

Stages: discover → download → register → extract → stitch → normalise → tag → store.

- --offline reads PDFs from tests/fixtures/pdfs/<source_id>/ and never contacts CDSCO.
- --dry-run writes records and review items to a JSONL file and does not touch the
  database. The eval harness scores that file (evals/run_evals.py --predictions).
- --reprocess runs extraction and tagging again on documents already registered,
  for example after a header map or keyword rule changes (EC-P1E-03).

A failing source does not stop the others, and a failure never deletes data that is
already loaded (EC-P1E-05).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ingestion.extract.headers import HeaderMap, load_header_map
from ingestion.extract.pdfplumber_extractor import PageTable, extract_pdf
from ingestion.extract.stitching import stitch
from ingestion.extract.table_quality import score_table
from ingestion.identity import disambiguate
from ingestion.normalise.record import (
    NormaliseContext,
    NormalisedRecord,
    assign_originators,
    build_record,
)
from ingestion.registry import parse_period
from ingestion.sources import SourceConfig, load_sources

logger = logging.getLogger("ingestion")


class PipelineError(RuntimeError):
    pass


@dataclass(frozen=True)
class DocumentInput:
    source_id: str
    url: str
    title: str
    path: Path
    sha256: str
    byte_size: int


@dataclass
class ReviewItem:
    kind: str  # extraction | tagging
    reason: str
    payload: dict[str, Any]


@dataclass
class DocumentOutput:
    document: DocumentInput
    records: list[NormalisedRecord] = field(default_factory=list)
    review: list[ReviewItem] = field(default_factory=list)
    page_count: int = 0
    tables_used: int = 0
    tables_skipped: int = 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _published_names(folder: Path) -> dict[str, tuple[str, str]]:
    """file name -> (CDSCO url, title), from an optional documents.tsv beside the PDFs.

    Without it a local PDF keeps a file:// URL, which is no use as a source link on the
    site, so PDFs downloaded from CDSCO should always be listed there.
    """
    path = folder / "documents.tsv"
    if not path.is_file():
        return {}
    names: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, url, title = (line.split("\t") + ["", ""])[:3]
        if url.startswith("https://"):
            names[name.strip()] = (url.strip(), title.strip())
    return names


def fixture_documents(fixtures_dir: Path, source_id: str) -> list[DocumentInput]:
    folder = fixtures_dir / source_id
    published = _published_names(folder)
    documents = []
    for path in sorted(folder.glob("*.pdf")):
        url, title = published.get(path.name, (path.resolve().as_uri(), ""))
        documents.append(
            DocumentInput(
                source_id=source_id,
                url=url,
                title=title or path.stem,
                path=path,
                sha256=_sha256(path),
                byte_size=path.stat().st_size,
            )
        )
    return documents


# Camelot only fills pages where pdfplumber found no table at all. It never replaces a
# table pdfplumber read: continuation pages have no header row, so their quality score
# stays low even when every row is right, and on the CT-18 list Camelot's versions split
# words ("I pilimumab", "N ote") on every page it replaced.


def _camelot_fallback(
    doc: DocumentInput, tables: list[PageTable], header_map: HeaderMap, page_count: int
) -> list[PageTable]:
    missing = set(range(1, page_count + 1)) - {table.page_number for table in tables}
    if not missing:
        return tables
    try:
        from ingestion.extract.camelot_extractor import extract_pdf as camelot_pdf

        fallback = camelot_pdf(doc.path)
    except Exception as exc:
        logger.warning("Camelot fallback unavailable for %s: %s", doc.title, exc)
        return tables
    added = []
    for table in fallback:
        if table.page_number in missing:
            table.quality = score_table(table.rows, header_map)
            added.append(table)
    if not added:
        return tables
    logger.info("%s: Camelot used for pages %s", doc.title, sorted({t.page_number for t in added}))
    return sorted(tables + added, key=lambda t: (t.page_number, t.table_index))


def process_document(
    doc: DocumentInput, source: SourceConfig, header_map: HeaderMap, ctx: NormaliseContext
) -> DocumentOutput:
    out = DocumentOutput(doc)
    extraction = extract_pdf(doc.path, header_map, record_bands=source.record_bands)
    if extraction.pages_without_text:
        from tempfile import TemporaryDirectory

        from ingestion.extract.ocr import ocr_pdf

        with TemporaryDirectory(prefix="cdsco-ocr-") as tmp:
            ocr_result = ocr_pdf(doc.path, Path(tmp) / "ocr.pdf")
            if ocr_result.used_ocr:
                extraction = extract_pdf(
                    ocr_result.path, header_map, record_bands=source.record_bands
                )
                for table in extraction.tables:
                    table.method = "ocr"
                    table.quality = min(table.quality, 0.79)
    extraction.tables = _camelot_fallback(doc, extraction.tables, header_map, extraction.page_count)
    out.page_count = extraction.page_count
    for page in extraction.pages_without_text:
        out.review.append(
            ReviewItem("extraction", "page has no text layer (needs OCR, Phase 4)", {"page": page})
        )

    stitched = stitch(extraction.tables, header_map)
    out.tables_used, out.tables_skipped = stitched.tables_used, stitched.tables_skipped
    for problem in stitched.problems:
        out.review.append(
            ReviewItem(
                "extraction",
                f"{problem.kind}: {problem.detail}",
                {"page": problem.page_number, "cells": list(problem.cells)},
            )
        )
    if stitched.mapping is not None:
        for header in stitched.mapping.unmapped:
            logger.warning("%s: unmapped header %r", doc.title, header)
    if extraction.tables and not stitched.rows:
        out.review.append(
            ReviewItem("extraction", "no rows extracted from a document with tables", {})
        )

    period = parse_period(doc.title)
    seen: dict[str, NormalisedRecord] = {}
    for row in stitched.rows:
        record = build_record(row, source, ctx, period)
        payload = {"record": record.to_json()}
        if record.blocking_reasons:
            out.review.append(ReviewItem("extraction", "; ".join(record.blocking_reasons), payload))
            continue
        if record.record_key in seen:
            # Same key twice in one document (EC-P1C-27): keep both, flag for review.
            record.record_key = disambiguate(
                record.record_key, f"{record.strength_raw}|{record.page_number}|{record.row_index}"
            )
            record.flags.append("duplicate_key_in_document")
            out.review.append(
                ReviewItem("extraction", "two rows share a permission number and product", payload)
            )
        seen[record.record_key] = record
        for note in record.review_notes:
            kind = "tagging" if note.startswith("tagging:") else "extraction"
            out.review.append(ReviewItem(kind, note, payload))
        out.records.append(record)
    assign_originators(out.records, ctx.ingredients)
    return out


# --- discovery -----------------------------------------------------------------------


async def _crawl(source: SourceConfig, storage_dir: Path) -> list[DocumentInput]:
    import httpx

    from app.core.config import get_settings
    from ingestion.crawler import Crawler

    settings = get_settings()
    headers = {"User-Agent": settings.crawler_user_agent}
    timeout = httpx.Timeout(60.0, connect=15.0)
    async with httpx.AsyncClient(headers=headers, timeout=timeout, follow_redirects=True) as client:
        crawler = Crawler(client, storage_dir, settings.crawler_rate_limit_per_sec)
        documents = []
        for link in await crawler.discover(source):
            downloaded = await crawler.download(link)
            documents.append(
                DocumentInput(
                    source_id=source.source_id,
                    url=link.url,
                    title=link.title,
                    path=downloaded.path,
                    sha256=downloaded.sha256,
                    byte_size=downloaded.byte_size,
                )
            )
        return documents


def discover(
    source: SourceConfig, *, offline: bool, fixtures_dir: Path, storage_dir: Path
) -> list[DocumentInput]:
    if offline:
        return fixture_documents(fixtures_dir, source.source_id)
    return asyncio.run(_crawl(source, storage_dir))


# --- runs ----------------------------------------------------------------------------


@dataclass
class RunSummary:
    documents: int = 0
    documents_skipped: int = 0
    records: int = 0
    review_items: int = 0
    failed_sources: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            "documents_skipped": self.documents_skipped,
            "records": self.records,
            "review_items": self.review_items,
            "failed_sources": self.failed_sources,
        }


def _selected_sources(config_dir: Path, source_ids: Sequence[str]) -> list[SourceConfig]:
    sources = load_sources(config_dir)
    if source_ids:
        known = {s.source_id for s in sources}
        unknown = [s for s in source_ids if s not in known]
        if unknown:
            raise PipelineError(f"Unknown source(s): {', '.join(unknown)}")
        return [s for s in sources if s.source_id in source_ids]
    return [s for s in sources if s.enabled]


def run_dry(
    *,
    config_dir: Path,
    fixtures_dir: Path,
    storage_dir: Path,
    source_ids: Sequence[str],
    offline: bool,
    out_path: Path,
    today: date,
) -> RunSummary:
    sources = _selected_sources(config_dir, source_ids)
    if offline and not any((fixtures_dir / s.source_id).is_dir() for s in sources):
        raise PipelineError(
            f"--offline needs fixture PDFs in {fixtures_dir}/<source_id>/ (none found)"
        )  # EC-P1E-04
    ctx = NormaliseContext.load(config_dir, today)
    summary = RunSummary()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as handle:
        for source in sources:
            try:
                header_map = load_header_map(config_dir, source.source_id)
                stage_started = time.perf_counter()
                documents = discover(
                    source, offline=offline, fixtures_dir=fixtures_dir, storage_dir=storage_dir
                )
                logger.info(
                    "Ingestion stage completed",
                    extra={
                        "event": "ingestion_stage_completed",
                        "stage": "discover",
                        "source_id": source.source_id,
                        "duration_ms": round((time.perf_counter() - stage_started) * 1000, 2),
                    },
                )
                for doc in documents:
                    output = process_document(doc, source, header_map, ctx)
                    summary.documents += 1
                    meta = {
                        "source_id": doc.source_id,
                        "document_sha256": doc.sha256,
                        "document_url": doc.url,
                    }
                    for record in output.records:
                        handle.write(
                            json.dumps({"type": "record", **meta, **record.to_json()}) + "\n"
                        )
                    for item in output.review:
                        line = {
                            "type": "review",
                            **meta,
                            "kind": item.kind,
                            "reason": item.reason,
                            **item.payload,
                        }
                        handle.write(json.dumps(line, default=str) + "\n")
                    summary.records += len(output.records)
                    summary.review_items += len(output.review)
            except Exception as exc:  # one source failing must not stop the others
                logger.exception("Source %s failed", source.source_id)
                summary.failed_sources[source.source_id] = f"{type(exc).__name__}: {exc}"
        handle.write(json.dumps({"type": "summary", **summary.as_dict()}) + "\n")
    return summary


def run_database(
    *,
    config_dir: Path,
    fixtures_dir: Path,
    storage_dir: Path,
    source_ids: Sequence[str],
    offline: bool,
    reprocess: bool,
    today: date,
) -> RunSummary:
    from sqlalchemy.orm import Session

    from app.core.db import get_engine
    from ingestion import store
    from ingestion.archive import archive_document
    from ingestion.registry import register_document

    sources = _selected_sources(config_dir, source_ids)
    ctx = NormaliseContext.load(config_dir, today)
    summary = RunSummary()
    hashes: list[str] = []

    # One connection for the whole run: the advisory lock belongs to the connection.
    with get_engine().connect() as connection, Session(bind=connection) as session:
        store.acquire_lock(session)
        try:
            version = store.start_dataset_version(session)
            session.commit()
            ingredient_ids = store.ensure_ingredients(session, ctx.ingredients)
            session.commit()

            for source in sources:
                try:
                    header_map = load_header_map(config_dir, source.source_id)
                    documents = discover(
                        source, offline=offline, fixtures_dir=fixtures_dir, storage_dir=storage_dir
                    )
                    from app.core.config import get_settings

                    archive_bucket = get_settings().raw_storage_s3_bucket
                except Exception as exc:
                    logger.exception("Source %s failed during discovery", source.source_id)
                    summary.failed_sources[source.source_id] = f"{type(exc).__name__}: {exc}"
                    continue
                for doc in documents:
                    try:
                        storage_path = archive_document(
                            doc.path, doc.source_id, doc.sha256, archive_bucket
                        )
                        registered = register_document(
                            session,
                            source_id=doc.source_id,
                            url=doc.url,
                            title=doc.title,
                            sha256=doc.sha256,
                            byte_size=doc.byte_size,
                            storage_path=storage_path,
                        )
                        session.commit()
                    except Exception as exc:
                        session.rollback()
                        logger.exception("Document %s could not be archived or registered", doc.url)
                        summary.failed_sources[source.source_id] = f"{type(exc).__name__}: {exc}"
                        continue
                    hashes.append(doc.sha256)
                    if registered.status == "processed" and not reprocess:
                        summary.documents_skipped += 1
                        continue
                    try:
                        stage_started = time.perf_counter()
                        output = process_document(doc, source, header_map, ctx)
                        logger.info(
                            "Ingestion stage completed",
                            extra={
                                "event": "ingestion_stage_completed",
                                "stage": "extract_normalise_tag",
                                "source_id": source.source_id,
                                "document_id": registered.id,
                                "duration_ms": round(
                                    (time.perf_counter() - stage_started) * 1000, 2
                                ),
                            },
                        )
                        previous_count = store.document_record_count(session, registered.id)
                        if not previous_count:
                            previous_count = store.previous_document_record_count(
                                session, registered.id
                            )
                        if not store.record_count_is_safe(previous_count, len(output.records)):
                            raise PipelineError(
                                f"Record-count check rejected {doc.title}: "
                                f"{previous_count} existing records, "
                                f"{len(output.records)} extracted"
                            )
                        persistence_started = time.perf_counter()
                        manufacturer_ids = store.ensure_manufacturers(session, output.records)
                        store.upsert_records(
                            session, registered.id, output.records, ingredient_ids, manufacturer_ids
                        )
                        for item in output.review:
                            store.queue_for_review(
                                session, registered.id, item.kind, item.payload, item.reason
                            )
                        store.set_document_status(session, registered.id, "processed")
                        session.commit()  # one transaction per document
                        logger.info(
                            "Ingestion stage completed",
                            extra={
                                "event": "ingestion_stage_completed",
                                "stage": "persist",
                                "source_id": source.source_id,
                                "document_id": registered.id,
                                "duration_ms": round(
                                    (time.perf_counter() - persistence_started) * 1000, 2
                                ),
                            },
                        )
                        summary.documents += 1
                        summary.records += len(output.records)
                        summary.review_items += len(output.review)
                    except Exception as exc:
                        session.rollback()
                        logger.exception("Document %s failed", doc.url)
                        store.set_document_status(session, registered.id, "failed")
                        session.commit()
                        summary.failed_sources[source.source_id] = f"{type(exc).__name__}: {exc}"

            ok = bool(sources) and not summary.failed_sources
            notes = "; ".join(f"{k}: {v}" for k, v in summary.failed_sources.items())
            store.finish_dataset_version(
                session, version, ok=ok, hashes=hashes, counts=summary.as_dict(), notes=notes
            )
            session.commit()
        finally:
            store.release_lock(session)
            session.commit()
    return summary


def _embed_after_load() -> int | str:
    """Embed new and changed records. A failure here never fails the run (EC-P3A-12)."""
    from sqlalchemy.orm import Session

    from app.core.config import get_settings
    from app.core.db import get_engine
    from ingestion.embeddings import EmbeddingUnavailable, embed_records, load_embedder

    settings = get_settings()
    started = time.perf_counter()
    try:
        embedder = load_embedder(
            settings.embedding_backend, settings.embedding_model, settings.embedding_dim
        )
        with Session(bind=get_engine()) as session:
            count = embed_records(session, embedder)
        logger.info(
            "Ingestion stage completed",
            extra={
                "event": "ingestion_stage_completed",
                "stage": "embed",
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return count
    except EmbeddingUnavailable as exc:
        logger.warning("Records not embedded: %s", exc)
        return f"skipped: {exc}"
    except Exception as exc:
        logger.exception("Embedding failed; records stay searchable by keyword")
        return f"failed: {type(exc).__name__}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ingest", description="Crawl, extract, normalise and tag CDSCO approval documents."
    )
    parser.add_argument(
        "--source", action="append", default=[], help="Only this source_id (repeatable)."
    )
    parser.add_argument(
        "--offline", action="store_true", help="Use fixture PDFs only; do not contact CDSCO."
    )
    parser.add_argument(
        "--dry-run",
        type=Path,
        metavar="OUT.jsonl",
        help="Write results to a file, not the database.",
    )
    parser.add_argument(
        "--reprocess", action="store_true", help="Process already-registered documents again."
    )
    parser.add_argument(
        "--no-embed",
        action="store_true",
        help="Skip embedding new and changed records after loading them.",
    )
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument("--fixtures-dir", type=Path, default=Path("tests/fixtures/pdfs"))
    parser.add_argument("--storage-dir", type=Path, default=Path("data/raw"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    common = {
        "config_dir": args.config_dir,
        "fixtures_dir": args.fixtures_dir,
        "storage_dir": args.storage_dir,
        "source_ids": args.source,
        "offline": args.offline,
        "today": date.today(),
    }
    try:
        if args.dry_run:
            summary = run_dry(out_path=args.dry_run, **common)
        else:
            summary = run_database(reprocess=args.reprocess, **common)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    result = summary.as_dict()
    if not args.dry_run and not args.no_embed:
        result["embedded"] = _embed_after_load()
    print(json.dumps(result, indent=2))
    return 1 if summary.failed_sources else 0


if __name__ == "__main__":
    raise SystemExit(main())
