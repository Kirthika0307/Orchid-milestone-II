"""Authenticated operational endpoints for ingestion, human review, and metrics."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.models import ApprovalRecord, DatasetVersion, ReviewQueueItem, SourceDocument
from app.core.ops import operational_metrics
from ingestion.jobs import run_ingestion_job
from ingestion.sources import load_sources

router = APIRouter(prefix="/admin", tags=["admin"])


def require_admin(
    settings: Annotated[Settings, Depends(get_settings)],
    supplied_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    configured = settings.admin_api_key
    if configured is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin API is not configured.",
        )
    if supplied_key is None or not hmac.compare_digest(supplied_key, configured.get_secret_value()):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid admin key.")


class IngestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_ids: list[str] = Field(default_factory=list, max_length=20)


class ReviewResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolved: bool


@router.get("/ingest", dependencies=[Depends(require_admin)])
def latest_ingestion(
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    latest = session.scalar(
        select(DatasetVersion).order_by(DatasetVersion.created_at.desc(), DatasetVersion.id.desc())
    )
    return {
        "run_id": latest.run_id if latest else None,
        "status": latest.status if latest else "not_started",
        "created_at": latest.created_at.isoformat() if latest else None,
        "published_at": latest.published_at.isoformat() if latest and latest.published_at else None,
        "notes": latest.notes if latest else None,
    }


@router.post("/ingest", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_admin)])
def start_ingestion(
    request: IngestionRequest,
    background_tasks: BackgroundTasks,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    sources = load_sources(settings.config_dir)
    enabled = {source.source_id for source in sources if source.enabled}
    selected = list(dict.fromkeys(request.source_ids))
    disabled = sorted(set(selected) - enabled)
    if disabled:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown or disabled source(s): {', '.join(disabled)}",
        )
    background_tasks.add_task(run_ingestion_job, "admin-ingest", selected)
    return {"status": "queued", "source_ids": selected or sorted(enabled)}


@router.get("/review", dependencies=[Depends(require_admin)])
def list_review_items(
    session: Annotated[Session, Depends(get_session)],
    resolved: bool | None = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    statement = (
        select(ReviewQueueItem, SourceDocument.source_id, SourceDocument.title)
        .outerjoin(SourceDocument, SourceDocument.id == ReviewQueueItem.source_document_id)
        .order_by(ReviewQueueItem.created_at, ReviewQueueItem.id)
        .limit(limit)
        .offset(offset)
    )
    if resolved is not None:
        statement = statement.where(ReviewQueueItem.resolved.is_(resolved))
    rows = session.execute(statement).all()
    return {
        "items": [
            {
                "id": item.id,
                "kind": item.kind,
                "reason": item.reason,
                "payload": item.payload,
                "resolved": item.resolved,
                "created_at": item.created_at.isoformat(),
                "source_id": source_id,
                "source_title": title,
            }
            for item, source_id, title in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.post("/review/{item_id}", dependencies=[Depends(require_admin)])
def resolve_review_item(
    item_id: int,
    request: ReviewResolution,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    item = session.get(ReviewQueueItem, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review item not found.")
    item.resolved = request.resolved
    session.commit()
    return {"id": item.id, "resolved": item.resolved}


@router.get("/metrics", dependencies=[Depends(require_admin)])
def metrics(
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    dataset = current_dataset(session)
    latest = session.scalar(
        select(DatasetVersion).order_by(DatasetVersion.created_at.desc(), DatasetVersion.id.desc())
    )
    pending_reviews = session.scalar(
        select(func.count(ReviewQueueItem.id)).where(ReviewQueueItem.resolved.is_(False))
    )
    records = session.scalar(select(func.count(ApprovalRecord.id)))
    published_at = latest.published_at if latest else None
    if published_at is not None:
        published_at = published_at.astimezone(UTC)
    return {
        **operational_metrics(),
        "dataset_version": dataset.dataset_version,
        "data_as_of": dataset.data_as_of,
        "last_successful_ingestion": published_at.isoformat() if published_at else None,
        "days_since_publish": (
            max(0, (datetime.now(UTC).date() - published_at.date()).days) if published_at else None
        ),
        "latest_pipeline_status": latest.status if latest else "not_started",
        "approval_records": int(records or 0),
        "unresolved_review_items": int(pending_reviews or 0),
    }
