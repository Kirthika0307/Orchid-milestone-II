"""GET /api/records/{id} (task P2.6): the full record, with its source cells and page."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.models import ActiveIngredient, ApprovalRecord, Manufacturer, SourceDocument
from app.search.retriever import RetrievedRecord, alerts_for, cancer_types_for
from app.search.service import serialise

router = APIRouter(tags=["records"])

MAX_ID = 2**63 - 1


@router.get("/api/records/{record_id}")
def get_record(
    record_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    row = session.execute(
        select(ApprovalRecord, ActiveIngredient, Manufacturer.canonical_name, SourceDocument)
        .outerjoin(ActiveIngredient, ActiveIngredient.id == ApprovalRecord.active_ingredient_id)
        .outerjoin(Manufacturer, Manufacturer.id == ApprovalRecord.manufacturer_id)
        .join(SourceDocument, SourceDocument.id == ApprovalRecord.source_document_id)
        .where(ApprovalRecord.id == record_id)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"No record with id {record_id}.")
    record, ingredient, manufacturer, document = row
    item = RetrievedRecord(
        record=record,
        inn=ingredient.inn if ingredient else None,
        drug_class=ingredient.drug_class if ingredient else None,
        manufacturer=manufacturer,
        source_title=document.title,
        source_url=document.url,
        score=0.0,
        cancer_types=cancer_types_for(session, [record.id])[record.id],
        alerts=alerts_for(session, [record.id], settings.nsq_match_min / 100)[record.id],
    )
    body = serialise(item)
    body.pop("match_reason")
    body["source"].update(
        {
            "source_id": document.source_id,
            "fetched_at": document.fetched_at.isoformat(),
            "period_start": document.period_start.isoformat() if document.period_start else None,
            "period_end": document.period_end.isoformat() if document.period_end else None,
            "sha256": document.sha256,
            "superseded_by": document.superseded_by,
        }
    )
    body.update(
        {
            "raw_text": record.raw_text,
            "row_index": record.row_index,
            "strength_parsed": record.strength,
            "originator_firm": ingredient.originator_firm if ingredient else None,
            "is_oncology": record.is_oncology,
            "tag": {
                "method": record.tag_method,
                "confidence": record.tag_confidence,
                "rationale": record.tag_rationale,
            },
            "extraction": {
                "method": record.extraction_method,
                "confidence": record.extraction_confidence,
            },
            "updated_at": record.updated_at.isoformat() if record.updated_at else None,
        }
    )
    dataset = current_dataset(session)
    body["dataset_version"] = dataset.dataset_version
    body["data_as_of"] = dataset.data_as_of
    return body
