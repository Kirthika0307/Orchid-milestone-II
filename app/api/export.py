"""GET /api/export.csv: export the current structured search results."""

from __future__ import annotations

import csv
import io
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.guardrails.disclaimer import DISCLAIMER
from app.search import service
from app.search.filters import SearchFilters, SearchRequest

router = APIRouter(tags=["export"])
EXPORT_PAGE_SIZE = 50
MAX_EXPORT_ROWS = 50_000

CSV_COLUMNS = (
    "Product name",
    "Active ingredient",
    "Brand name",
    "Category",
    "Approved indication",
    "Dosage form",
    "Strength",
    "Manufacturer or importer",
    "Origin",
    "Approval date",
    "Approval year",
    "CDSCO permission number",
    "Source document",
    "Source page",
    "Why this matches",
    "NSQ alerts",
    "Raw source values",
)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


@router.get("/api/export.csv", response_class=Response)
def export_csv(
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    filters: Annotated[SearchFilters, Depends()],
    query: Annotated[str, Query(max_length=500)] = "",
) -> Response:
    first = service.search(
        session,
        SearchRequest(
            query=query,
            filters=filters,
            page=1,
            page_size=EXPORT_PAGE_SIZE,
            include_answer=False,
        ),
        settings,
    )
    results = list(first["results"])
    total = min(first["total"], MAX_EXPORT_ROWS)
    for page in range(2, (total + EXPORT_PAGE_SIZE - 1) // EXPORT_PAGE_SIZE + 1):
        response = service.search(
            session,
            SearchRequest(
                query=query,
                filters=filters,
                page=page,
                page_size=EXPORT_PAGE_SIZE,
                include_answer=False,
            ),
            settings,
        )
        results.extend(response["results"])

    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("Disclaimer", DISCLAIMER))
    writer.writerow(("Notice", "Not a medical advisor. Not affiliated with CDSCO."))
    if first["data_as_of"]:
        writer.writerow(("Data as of", first["data_as_of"]))
    writer.writerow(CSV_COLUMNS)
    for record in results[:MAX_EXPORT_ROWS]:
        source = record.get("source") or {}
        raw = record.get("raw_text") or {}
        alerts = record.get("alerts") or []
        writer.writerow(
            _cell(value)
            for value in (
                record.get("product_name"),
                record.get("active_ingredient"),
                record.get("brand_name"),
                record.get("category"),
                record.get("indication"),
                record.get("dosage_form"),
                record.get("strength"),
                record.get("manufacturer") or record.get("firm_name_raw"),
                record.get("origin"),
                record.get("approval_date"),
                record.get("approval_year"),
                record.get("permission_number"),
                source.get("link"),
                source.get("page"),
                record.get("match_reason"),
                "; ".join(
                    f"{alert.get('batch_number') or 'batch not stated'}: {alert.get('message', '')}"
                    for alert in alerts
                ),
                "; ".join(f"{key}: {value}" for key, value in raw.items()),
            )
        )
    if first["total"] > MAX_EXPORT_ROWS:
        writer.writerow(
            (
                "Export limit",
                f"Only the first {MAX_EXPORT_ROWS} of {first['total']} matching records "
                "were exported.",
            )
        )

    return Response(
        content=stream.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="omii-cdsco-records.csv"'},
    )
