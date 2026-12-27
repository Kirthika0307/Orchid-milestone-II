"""Counts and yearly trends from SQL (task P3.9).

The numbers always come from the database (EC-P3A-18); the answer model only describes
the numbers it is given. Years with no approvals are listed as zero, not left out
(EC-P3A-16), and the current year is marked as partial ("to date", EC-P3A-17).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import ApprovalRecord
from app.search.retriever import SearchPlan, candidates


def yearly_counts(
    session: Session, plan: SearchPlan, *, today: date, coverage: dict[str, int | None]
) -> list[dict[str, Any]]:
    c = candidates(plan)
    rows = session.execute(
        select(ApprovalRecord.approval_year, func.count())
        .select_from(c)
        .join(ApprovalRecord, ApprovalRecord.id == c.c.id)
        .group_by(ApprovalRecord.approval_year)
    ).all()
    counts = {int(year): int(n) for year, n in rows if year is not None}
    unknown = sum(int(n) for year, n in rows if year is None)

    f = plan.filters
    low = f.approval_year_min or coverage.get("year_min") or (min(counts) if counts else None)
    high = f.approval_year_max or coverage.get("year_max") or (max(counts) if counts else None)
    if low is None or high is None:
        return []
    high = min(high, today.year)
    series = [
        {
            "year": year,
            "count": counts.get(year, 0),
            "partial": year == today.year,
            "label": f"{year} (to date)" if year == today.year else str(year),
        }
        for year in range(low, high + 1)
    ]
    if unknown:
        series.append({"year": None, "count": unknown, "partial": False, "label": "date unknown"})
    return series


def stats(
    session: Session,
    plan: SearchPlan,
    *,
    total: int,
    shown: int,
    intent: str | None,
    today: date,
    coverage: dict[str, int | None],
) -> dict[str, Any]:
    out: dict[str, Any] = {"total_matches": total, "shown": shown}
    if intent in ("count", "trend"):
        out["by_year"] = yearly_counts(session, plan, today=today, coverage=coverage)
        out["dataset_years"] = [coverage.get("year_min"), coverage.get("year_max")]
    return out
