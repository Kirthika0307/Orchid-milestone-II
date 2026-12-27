"""GET /api/facets (task P2.7): filter values with record counts."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.models import ActiveIngredient, ApprovalRecord, Manufacturer, RecordCancerType
from app.search.vocab import vocabulary

router = APIRouter(tags=["facets"])

MAX_NAMED_VALUES = 500


def _counts(session: Session, stmt: Select[*tuple[Any, ...]]) -> list[dict[str, Any]]:
    return [
        {"value": row[0], "count": int(row[1])}
        for row in session.execute(stmt)
        if row[0] is not None
    ]


@router.get("/api/facets")
def facets(
    session: Annotated[Session, Depends(get_session)],
    include_non_oncology: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    scope = [] if include_non_oncology else [ApprovalRecord.is_oncology.is_(True)]
    record_count = func.count(ApprovalRecord.id)

    def grouped(column: Any, *joins: Any, limit: int | None = None) -> Select[*tuple[Any, ...]]:
        stmt = select(column, record_count).select_from(ApprovalRecord)
        for target, on in joins:
            stmt = stmt.join(target, on)
        stmt = stmt.where(*scope).group_by(column).order_by(record_count.desc(), column)
        return stmt.limit(limit) if limit else stmt

    categories = _counts(session, grouped(ApprovalRecord.product_category))
    biosimilars = session.execute(
        select(record_count).where(*scope, ApprovalRecord.is_biosimilar.is_(True))
    ).scalar_one()
    if biosimilars and not any(c["value"] == "biosimilar" for c in categories):
        categories.append({"value": "biosimilar", "count": int(biosimilars)})

    years = _counts(
        session,
        select(ApprovalRecord.approval_year, record_count)
        .where(*scope)
        .group_by(ApprovalRecord.approval_year)
        .order_by(ApprovalRecord.approval_year),
    )
    dataset = current_dataset(session)
    vocab = vocabulary()
    return {
        "cancer_types": _counts(
            session,
            grouped(
                RecordCancerType.cancer_type,
                (RecordCancerType, RecordCancerType.record_id == ApprovalRecord.id),
            ),
        ),
        "product_categories": categories,
        "active_ingredients": _counts(
            session,
            grouped(
                ActiveIngredient.inn,
                (ActiveIngredient, ActiveIngredient.id == ApprovalRecord.active_ingredient_id),
                limit=MAX_NAMED_VALUES,
            ),
        ),
        "brand_names": _counts(
            session,
            grouped(ApprovalRecord.brand_name, limit=MAX_NAMED_VALUES),
        ),
        "manufacturers": _counts(
            session,
            grouped(
                Manufacturer.canonical_name,
                (Manufacturer, Manufacturer.id == ApprovalRecord.manufacturer_id),
                limit=MAX_NAMED_VALUES,
            ),
        ),
        "dosage_forms": _counts(session, grouped(ApprovalRecord.dosage_form)),
        "origins": _counts(session, grouped(ApprovalRecord.origin)),
        "oncology_roles": _counts(session, grouped(ApprovalRecord.oncology_role)),
        "approval_years": years,
        "coverage": {
            "year_min": years[0]["value"] if years else None,
            "year_max": years[-1]["value"] if years else None,
        },
        "valid_values": {
            "cancer_types": list(vocab.cancer_types),
            "product_categories": list(vocab.categories),
            "dosage_forms": list(vocab.dosage_forms),
            "origins": ["imported", "domestic"],
        },
        "dataset_version": dataset.dataset_version,
        "data_as_of": dataset.data_as_of,
    }
