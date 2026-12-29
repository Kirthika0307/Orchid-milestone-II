"""GET /api/export.csv: export the current structured search results."""

from __future__ import annotations

import csv
import io
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import ValidationError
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


def export_filters(
    cancer_types: Annotated[list[str] | None, Query()] = None,
    product_categories: Annotated[list[str] | None, Query()] = None,
    active_ingredients: Annotated[list[str] | None, Query()] = None,
    brand_names: Annotated[list[str] | None, Query()] = None,
    dosage_forms: Annotated[list[str] | None, Query()] = None,
    manufacturers: Annotated[list[str] | None, Query()] = None,
    strength: Annotated[str | None, Query(max_length=60)] = None,
    approval_year_min: int | None = None,
    approval_year_max: int | None = None,
    origin: Literal["imported", "domestic"] | None = None,
    is_biosimilar: bool | None = None,
    include_supportive: bool = False,
) -> SearchFilters:
    """The search filters as query parameters, named as in the POST /api/search body.

    FastAPI cannot read a model with list fields from the query string through
    Depends(), so the parameters are listed here and validated by SearchFilters.
    """
    values: dict[str, Any] = {
        "cancer_types": cancer_types or [],
        "product_categories": product_categories or [],
        "active_ingredients": active_ingredients or [],
        "brand_names": brand_names or [],
        "dosage_forms": dosage_forms or [],
        "manufacturers": manufacturers or [],
        "strength": strength,
        "approval_year_min": approval_year_min,
        "approval_year_max": approval_year_max,
        "origin": origin,
        "is_biosimilar": is_biosimilar,
        "include_supportive": include_supportive,
    }
    try:
        return SearchFilters(**values)
    except ValidationError as error:
        detail = [{"loc": ["query", *e["loc"]], "msg": e["msg"]} for e in error.errors()]
        raise HTTPException(status_code=422, detail=detail) from None


@router.get("/api/export.csv", response_class=Response)
def export_csv(
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    filters: Annotated[SearchFilters, Depends(export_filters)],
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
