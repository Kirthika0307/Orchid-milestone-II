"""Write pipeline output to PostgreSQL (tasks P1.15, P1.16, P1.20, P1.22).

- Records are upserted on record_key, so a re-run updates rows instead of adding them.
- Manual corrections win: if a person set tag_method = 'manual', a re-run keeps the
  tag fields and cancer types as they are (EC-P1E-06).
- Rows that failed validation go to review_queue, not to approval_records.
- Only one pipeline run at a time, using a PostgreSQL advisory lock (EC-P1A-16).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.models import (
    ActiveIngredient,
    ApprovalRecord,
    DatasetVersion,
    Manufacturer,
    RecordCancerType,
    ReviewQueueItem,
    SourceDocument,
)
from ingestion.normalise.ingredients import IngredientIndex
from ingestion.normalise.record import NormalisedRecord

PIPELINE_LOCK_ID = 7_241_001  # any constant; shared by every pipeline process

TAG_FIELDS = (
    "is_oncology",
    "oncology_role",
    "tag_method",
    "tag_confidence",
    "tag_rationale",
    "product_category",
)


class PipelineLocked(RuntimeError):
    pass


def acquire_lock(session: Session) -> None:
    locked = session.execute(
        text("SELECT pg_try_advisory_lock(:id)"), {"id": PIPELINE_LOCK_ID}
    ).scalar()
    if not locked:
        raise PipelineLocked("Another pipeline run is in progress. Try again when it finishes.")


def release_lock(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": PIPELINE_LOCK_ID})


def start_dataset_version(session: Session) -> DatasetVersion:
    version = DatasetVersion(run_id=uuid.uuid4().hex, status="building")
    session.add(version)
    session.flush()
    return version


def document_record_count(session: Session, document_id: int) -> int:
    return int(
        session.scalar(
            select(func.count(ApprovalRecord.id)).where(
                ApprovalRecord.source_document_id == document_id
            )
        )
        or 0
    )


def previous_document_record_count(session: Session, document_id: int) -> int:
    document = session.get(SourceDocument, document_id)
    if document is None:
        return 0
    from ingestion.registry import logical_key

    expected_key = logical_key(document.source_id, document.title or "")
    candidates = session.scalars(
        select(SourceDocument)
        .where(
            SourceDocument.source_id == document.source_id,
            SourceDocument.id != document_id,
            SourceDocument.status == "processed",
        )
        .order_by(SourceDocument.period_end.desc().nullslast(), SourceDocument.id.desc())
    )
    for previous in candidates:
        if logical_key(previous.source_id, previous.title or "") == expected_key:
            return document_record_count(session, previous.id)
    return 0


def record_count_is_safe(previous_count: int, extracted_count: int) -> bool:
    return previous_count == 0 or extracted_count >= previous_count * 0.9


def finish_dataset_version(
    session: Session,
    version: DatasetVersion,
    *,
    ok: bool,
    hashes: list[str],
    counts: dict[str, Any],
    notes: str,
) -> None:
    version.status = "published" if ok else "failed"
    version.published_at = datetime.now(UTC) if ok else None
    version.document_hashes = hashes
    version.record_counts = counts
    version.notes = notes or None


def ensure_ingredients(session: Session, index: IngredientIndex) -> dict[str, int]:
    for entry in index.entries.values():
        session.execute(
            insert(ActiveIngredient)
            .values(inn=entry.inn, drug_class=entry.category, originator_firm=entry.originator_firm)
            .on_conflict_do_nothing(index_elements=["inn"])
        )
    return {
        inn: id_ for id_, inn in session.execute(select(ActiveIngredient.id, ActiveIngredient.inn))
    }


def ensure_manufacturers(session: Session, records: Iterable[NormalisedRecord]) -> dict[str, int]:
    names: dict[str, set[str]] = {}
    for record in records:
        if record.manufacturer:
            names.setdefault(record.manufacturer, set())
            if record.firm_name_raw and record.firm_name_raw != record.manufacturer:
                names[record.manufacturer].add(record.firm_name_raw)
    for canonical, aliases in names.items():
        session.execute(
            insert(Manufacturer)
            .values(canonical_name=canonical, aliases=sorted(aliases))
            .on_conflict_do_nothing(index_elements=["canonical_name"])
        )
    return {
        name: id_
        for id_, name in session.execute(select(Manufacturer.id, Manufacturer.canonical_name))
    }


def _rekey_moved_row(
    session: Session, document_id: int, record: NormalisedRecord, batch_keys: set[str]
) -> None:
    """Give an existing row the record's new key when only the key has changed.

    A record's key includes its ingredient, so adding an ingredient to the dictionary
    changes the key of rows that were stored before. Without this, reprocessing the
    document would insert those rows a second time and leave the old copies behind.
    The same document position (page and row) identifies the old row; renaming it
    keeps its manual tag corrections and quality-alert links.
    """
    if record.page_number is None or record.row_index is None:
        return
    exists = select(ApprovalRecord.id).where(ApprovalRecord.record_key == record.record_key)
    if session.execute(exists).first() is not None:
        return
    old = session.execute(
        select(ApprovalRecord.id, ApprovalRecord.record_key).where(
            ApprovalRecord.source_document_id == document_id,
            ApprovalRecord.page_number == record.page_number,
            ApprovalRecord.row_index == record.row_index,
        )
    ).all()
    # Only an unambiguous match, and never a row whose key this run still produces.
    if len(old) == 1 and old[0].record_key not in batch_keys:
        session.execute(
            update(ApprovalRecord)
            .where(ApprovalRecord.id == old[0].id)
            .values(record_key=record.record_key)
        )


def upsert_records(
    session: Session,
    document_id: int,
    records: list[NormalisedRecord],
    ingredient_ids: dict[str, int],
    manufacturer_ids: dict[str, int],
) -> int:
    batch_keys = {record.record_key for record in records}
    for record in records:
        _rekey_moved_row(session, document_id, record, batch_keys)
        values = {
            "record_key": record.record_key,
            "source_document_id": document_id,
            "page_number": record.page_number,
            "row_index": record.row_index,
            "raw_text": record.raw_text,
            "product_name": record.product_name,
            "brand_name": record.brand_name,
            "active_ingredient_id": ingredient_ids.get(record.inns[0]) if record.inns else None,
            "active_ingredient_raw": record.active_ingredient_raw,
            "indication": record.indication,
            "dosage_form": record.dosage_form,
            "strength_raw": record.strength_raw,
            "strength": record.strength or None,
            "route": record.route,
            "manufacturer_id": manufacturer_ids.get(record.manufacturer or ""),
            "firm_name_raw": record.firm_name_raw,
            "origin": record.origin,
            "approval_date": record.approval_date,
            "permission_number": record.permission_number,
            "product_category": record.product_category,
            "is_biosimilar": record.is_biosimilar,
            "is_originator": record.is_originator,
            "is_oncology": record.is_oncology,
            "oncology_role": record.oncology_role,
            "tag_method": record.tag_method,
            "tag_confidence": record.tag_confidence,
            "tag_rationale": record.tag_rationale,
            "extraction_method": record.extraction_method,
            "extraction_confidence": record.extraction_confidence,
            "search_text": record.search_text,
        }
        stmt = insert(ApprovalRecord).values(**values)
        manual = ApprovalRecord.tag_method == "manual"
        updates: dict[str, Any] = {
            k: stmt.excluded[k] for k in values if k not in ("record_key", *TAG_FIELDS)
        }
        for name in TAG_FIELDS:
            updates[name] = case((manual, getattr(ApprovalRecord, name)), else_=stmt.excluded[name])
        # A changed search text makes the stored vector stale: clear it so the next
        # embedding run replaces it (task P3.1).
        text_changed = ApprovalRecord.search_text.is_distinct_from(stmt.excluded.search_text)
        updates["embedding"] = case((text_changed, None), else_=ApprovalRecord.embedding)
        updates["embedding_model"] = case(
            (text_changed, None), else_=ApprovalRecord.embedding_model
        )
        updates["updated_at"] = text("now()")
        record_id = session.execute(
            stmt.on_conflict_do_update(index_elements=["record_key"], set_=updates).returning(
                ApprovalRecord.id, ApprovalRecord.tag_method
            )
        ).one()
        if record_id.tag_method != "manual":
            session.execute(
                delete(RecordCancerType).where(RecordCancerType.record_id == record_id.id)
            )
            for cancer_type in record.cancer_types:
                session.add(RecordCancerType(record_id=record_id.id, cancer_type=cancer_type))
    return len(records)


def queue_for_review(
    session: Session, document_id: int | None, kind: str, payload: dict[str, Any], reason: str
) -> None:
    session.add(
        ReviewQueueItem(source_document_id=document_id, kind=kind, payload=payload, reason=reason)
    )


def set_document_status(session: Session, document_id: int, status: str) -> None:
    document = session.get(SourceDocument, document_id)
    if document is not None:
        document.status = status
