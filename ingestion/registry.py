"""Document registry (tasks P1.3, P1.4).

Each downloaded file becomes one source_documents row, keyed by its SHA-256, so the
same PDF reached through two URLs is stored once (EC-P1A-06) and an unchanged file is
not processed again.

A newer version of the same logical document (for example the CT-18 list extended
from March to June 2026, under a new file name) supersedes the older one. Records from
the older version are never deleted; they keep pointing at the document they came
from (EC-P1A-10).
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import SourceDocument
from ingestion.text import MONTH_PATTERN, MONTHS, match_key

_PERIOD = re.compile(
    rf"\b({MONTH_PATTERN})\b[\s,.]*(\d{{4}})\s*(?:-|to|till|until)\s*({MONTH_PATTERN})\b[\s,.]*(\d{{4}})",
    re.IGNORECASE,
)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_period(text: str) -> tuple[date, date] | None:
    """A covered period such as "Jan, 2020 - June 2026" → (2020-01-01, 2026-06-30)."""
    match = _PERIOD.search(text.replace("\u2013", "-").replace("\u2014", "-"))
    if not match:
        return None
    m1, y1, m2, y2 = match.groups()
    start = date(int(y1), MONTHS[m1.lower()], 1)
    end = _month_end(int(y2), MONTHS[m2.lower()])
    return (start, end) if start <= end else None


def logical_key(source_id: str, title: str) -> str:
    """Identity of a document across versions: its title without the covered period."""
    without_period = _PERIOD.sub(" ", title.replace("\u2013", "-"))
    return f"{source_id}:{match_key(without_period)}"


@dataclass(frozen=True)
class RegisteredDocument:
    id: int
    is_new: bool
    superseded: bool
    status: str


def register_document(
    session: Session,
    *,
    source_id: str,
    url: str,
    title: str,
    sha256: str,
    byte_size: int,
    storage_path: str | Path,
) -> RegisteredDocument:
    existing = session.scalar(select(SourceDocument).where(SourceDocument.sha256 == sha256))
    if existing is not None:
        if (existing.url or "").startswith("file:") and not url.startswith("file:"):
            # Loaded earlier from a local copy: give it the address CDSCO publishes it at.
            existing.url, existing.title = url, title
            session.flush()
        return RegisteredDocument(
            existing.id,
            is_new=False,
            superseded=existing.superseded_by is not None,
            status=existing.status,
        )

    period = parse_period(title)
    doc = SourceDocument(
        source_id=source_id,
        url=url,
        title=title,
        period_start=period[0] if period else None,
        period_end=period[1] if period else None,
        sha256=sha256,
        byte_size=byte_size,
        storage_path=str(storage_path),
        fetched_at=datetime.now(UTC),
        status="pending",
    )
    session.add(doc)
    session.flush()

    # Link versions of the same logical document by their covered period (EC-P1A-08/09).
    key = logical_key(source_id, title)
    versions = [
        d
        for d in session.scalars(
            select(SourceDocument).where(SourceDocument.source_id == source_id)
        )
        if d.period_end is not None and logical_key(source_id, d.title or "") == key
    ]
    if doc.period_end is not None and len(versions) > 1:
        newest = max(versions, key=lambda d: (d.period_end or date.min, d.id))
        for version in versions:
            version.superseded_by = None if version.id == newest.id else newest.id
        session.flush()
    return RegisteredDocument(
        doc.id, is_new=True, superseded=doc.superseded_by is not None, status=doc.status
    )
