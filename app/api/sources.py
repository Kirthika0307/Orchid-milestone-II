"""GET /api/sources (task P2.8): source documents with fetch dates, for coverage."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.models import ApprovalRecord, SourceDocument

router = APIRouter(tags=["sources"])


@router.get("/api/sources")
def sources(session: Annotated[Session, Depends(get_session)]) -> dict[str, Any]:
    counts = (
        select(
            ApprovalRecord.source_document_id.label("document_id"),
            func.count(ApprovalRecord.id).label("records"),
            func.count(ApprovalRecord.id)
            .filter(ApprovalRecord.is_oncology.is_(True))
            .label("oncology_records"),
        )
        .group_by(ApprovalRecord.source_document_id)
        .subquery()
    )
    rows = session.execute(
        select(SourceDocument, counts.c.records, counts.c.oncology_records)
        .outerjoin(counts, counts.c.document_id == SourceDocument.id)
        .order_by(SourceDocument.source_id, SourceDocument.fetched_at.desc(), SourceDocument.id)
    ).all()
    dataset = current_dataset(session)
    return {
        "sources": [
            {
                "id": doc.id,
                "source_id": doc.source_id,
                "title": doc.title,
                "url": doc.url,
                "period_start": doc.period_start.isoformat() if doc.period_start else None,
                "period_end": doc.period_end.isoformat() if doc.period_end else None,
                "fetched_at": doc.fetched_at.isoformat(),
                "status": doc.status,
                "superseded_by": doc.superseded_by,
                "records": int(records or 0),
                "oncology_records": int(oncology or 0),
            }
            for doc, records, oncology in rows
        ],
        "total": len(rows),
        "dataset_version": dataset.dataset_version,
        "data_as_of": dataset.data_as_of,
    }
