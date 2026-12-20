"""The published dataset version shown on every response (architecture.md §6.2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import DatasetVersion


@dataclass(frozen=True)
class DatasetInfo:
    dataset_version: str | None  # e.g. "2026-12-15T02:00:00Z#41"
    data_as_of: str | None  # ISO date of the latest published run


def current_dataset(session: Session) -> DatasetInfo:
    row = session.execute(
        select(DatasetVersion.id, DatasetVersion.published_at)
        .where(DatasetVersion.status == "published", DatasetVersion.published_at.is_not(None))
        .order_by(DatasetVersion.published_at.desc(), DatasetVersion.id.desc())
        .limit(1)
    ).first()
    if row is None or row.published_at is None:
        return DatasetInfo(None, None)
    published = row.published_at.astimezone(UTC)
    return DatasetInfo(f"{published:%Y-%m-%dT%H:%M:%SZ}#{row.id}", published.date().isoformat())
