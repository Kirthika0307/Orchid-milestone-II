"""GET /api/trends: aggregates calculated from loaded oncology records."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.models import ApprovalRecord, Manufacturer

router = APIRouter(tags=["trends"])


@router.get("/api/trends")
def trends(session: Annotated[Session, Depends(get_session)]) -> dict[str, Any]:
    records = ApprovalRecord.is_oncology.is_(True)
    year_rows = session.execute(
        select(ApprovalRecord.approval_year, func.count(ApprovalRecord.id))
        .where(records)
        .group_by(ApprovalRecord.approval_year)
        .order_by(ApprovalRecord.approval_year)
    ).all()
    year_category_rows = session.execute(
        select(
            ApprovalRecord.approval_year,
            ApprovalRecord.product_category,
            func.count(ApprovalRecord.id),
        )
        .where(records, ApprovalRecord.approval_year.is_not(None))
        .group_by(ApprovalRecord.approval_year, ApprovalRecord.product_category)
        .order_by(ApprovalRecord.approval_year, ApprovalRecord.product_category)
    ).all()
    category_rows = session.execute(
        select(ApprovalRecord.product_category, func.count(ApprovalRecord.id))
        .where(records)
        .group_by(ApprovalRecord.product_category)
        .order_by(func.count(ApprovalRecord.id).desc(), ApprovalRecord.product_category)
    ).all()
    manufacturer_name = func.coalesce(
        Manufacturer.canonical_name, ApprovalRecord.firm_name_raw, "Not stated"
    )
    manufacturer_rows = session.execute(
        select(manufacturer_name, func.count(ApprovalRecord.id))
        .outerjoin(Manufacturer, Manufacturer.id == ApprovalRecord.manufacturer_id)
        .where(records)
        .group_by(manufacturer_name)
        .order_by(func.count(ApprovalRecord.id).desc(), manufacturer_name)
        .limit(10)
    ).all()
    total = int(session.execute(select(func.count(ApprovalRecord.id)).where(records)).scalar_one())
    source_total = int(
        session.execute(
            select(func.count(func.distinct(ApprovalRecord.source_document_id))).where(records)
        ).scalar_one()
    )
    year_min = next((int(year) for year, _ in year_rows if year is not None), None)
    year_max = next(
        (int(year) for year, _ in reversed(year_rows) if year is not None),
        None,
    )
    today = date.today()
    if year_max is not None:
        year_max = min(year_max, today.year)
    counts = {int(year): int(count) for year, count in year_rows if year is not None}
    categories = [category or "Unclassified" for category, _ in category_rows]
    year_category_counts = {
        (int(year), category or "Unclassified"): int(count)
        for year, category, count in year_category_rows
        if year is not None
    }
    yearly = (
        [
            {
                "year": year,
                "count": counts.get(year, 0),
                "partial": year == today.year,
                "label": f"{year} (to date)" if year == today.year else str(year),
            }
            for year in range(year_min, year_max + 1)
        ]
        if year_min is not None and year_max is not None
        else []
    )
    unknown_year_count = sum(int(count) for year, count in year_rows if year is None)
    if unknown_year_count:
        yearly.append(
            {
                "year": None,
                "count": unknown_year_count,
                "partial": False,
                "label": "Date unknown",
            }
        )

    dataset = current_dataset(session)
    return {
        "total_records": total,
        "source_documents": source_total,
        "coverage": {"year_min": year_min, "year_max": year_max},
        "by_year": yearly,
        "by_year_category": (
            [
                {
                    "year": year,
                    "category": category,
                    "count": year_category_counts.get((year, category), 0),
                }
                for year in range(year_min, year_max + 1)
                for category in categories
            ]
            if year_min is not None and year_max is not None
            else []
        ),
        "by_category": [
            {"category": category or "Unclassified", "count": int(count)}
            for category, count in category_rows
        ],
        "top_manufacturers": [
            {"manufacturer": name, "count": int(count)} for name, count in manufacturer_rows
        ],
        "dataset_version": dataset.dataset_version,
        "data_as_of": dataset.data_as_of,
    }
