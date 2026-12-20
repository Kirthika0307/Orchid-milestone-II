"""Structured and full-text retrieval (tasks P2.2 and P2.3, architecture.md §7.3).

Every value reaches PostgreSQL as a bound parameter; `%`, `_` and `\\` are escaped in
LIKE patterns (EC-P2-19). Within one filter, values are OR'ed; filters are AND'ed
(EC-P2-06).

Ranking, when there is query text:
    ts_rank(search_tsv, OR-query) + word_similarity(query, product_name)
    + 1.0 if the record's INN was named (as INN or brand) in the query or filters
    + 0.5 if one of its cancer types was named
    + 0.5 if the query asks for biosimilars and the record is one
Ties, and queries with no text, sort by approval date (newest first) then id, so pages
never repeat or skip records (EC-P2-01, EC-P2-23). Vector similarity and RRF are added
in Phase 3 (P3.2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import (
    Float,
    Select,
    Text,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from app.core.models import (
    ActiveIngredient,
    ApprovalRecord,
    Manufacturer,
    NsqAlert,
    RecordAlert,
    RecordCancerType,
    SourceDocument,
)
from app.search.filters import SearchFilters
from app.search.vocab import CONTAINER_FORMS

INN_BOOST = 1.0
CANCER_TYPE_BOOST = 0.5
BIOSIMILAR_BOOST = 0.5
WORD_SIMILARITY_MIN = 0.6
# The category filter's own copy, so it is not confused with the join in results_statement.
_IngredientClass = aliased(ActiveIngredient)
BIOSIMILAR_WORDS = frozenset({"biosimilar", "biosimilars", "similar", "biologic", "biologics"})


@dataclass
class SearchPlan:
    """Filters after name resolution, plus what the free-text query contributed."""

    filters: SearchFilters
    ingredient_ids: list[int] = field(default_factory=list)  # from ingredient + brand filters
    ingredient_inns: list[str] = field(default_factory=list)  # their INNs, for combo products
    ingredient_text: list[str] = field(default_factory=list)  # unresolved values: text match
    manufacturer_ids: list[int] = field(default_factory=list)
    manufacturer_text: list[str] = field(default_factory=list)
    query_text: str = ""  # cleaned query, for the trigram match on product names
    query_terms: list[str] = field(default_factory=list)  # query words without stop words
    query_ingredient_ids: list[int] = field(default_factory=list)
    query_cancer_types: list[str] = field(default_factory=list)

    @property
    def has_ingredient_filter(self) -> bool:
        return bool(self.ingredient_ids or self.ingredient_text)

    @property
    def has_query(self) -> bool:
        return bool(self.query_terms)

    @property
    def names_ingredient(self) -> bool:
        """The user asked for a specific ingredient, in the filters or the query."""
        return self.has_ingredient_filter or bool(self.query_ingredient_ids)


def escape_like(value: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", value)


def _contains(column: Any, value: str) -> ColumnElement[bool]:
    return column.ilike(f"%{escape_like(value)}%", escape="\\")  # type: ignore[no-any-return]


def strength_pattern(text: str) -> str | None:
    """'440 mg' -> a regex that finds 440mg / 440 MG / 440 mg/vial, but not 1440 mg."""
    tokens = re.findall(r"\d+(?:\.\d+)?|[a-zµμ]+|/", text.lower())
    if not tokens:
        return None
    body = r"\s*".join(re.escape(t) for t in tokens)
    return rf"(^|[^0-9.]){body}"


def _cancer_type_exists(types: list[str]) -> ColumnElement[bool]:
    return (
        select(RecordCancerType.record_id)
        .where(
            RecordCancerType.record_id == ApprovalRecord.id,
            RecordCancerType.cancer_type.in_(types),
        )
        .correlate(ApprovalRecord)
        .exists()
    )


def filter_conditions(plan: SearchPlan, *, skip_origin: bool = False) -> list[ColumnElement[bool]]:
    f = plan.filters
    record = ApprovalRecord
    conditions: list[ColumnElement[bool]] = []

    if not f.include_non_oncology:
        conditions.append(record.is_oncology.is_(True))
    if not f.include_supportive and not plan.names_ingredient:
        # Asking for an ingredient by name overrides the default exclusion (EC-P2-09).
        conditions.append(record.oncology_role.is_distinct_from("supportive"))

    if f.cancer_types:
        conditions.append(_cancer_type_exists(f.cancer_types))

    if f.product_categories:
        # Categories overlap: a trastuzumab biosimilar is also a monoclonal antibody
        # (EC-P2-11), so the record's own category, its INN's class and the biosimilar
        # flag all count.
        options: list[ColumnElement[bool]] = [
            record.product_category.in_(f.product_categories),
            select(_IngredientClass.id)
            .where(
                _IngredientClass.id == record.active_ingredient_id,
                _IngredientClass.drug_class.in_(f.product_categories),
            )
            .correlate(ApprovalRecord)
            .exists(),
        ]
        if "biosimilar" in f.product_categories:
            options.append(record.is_biosimilar.is_(True))
        conditions.append(or_(*options))

    if plan.has_ingredient_filter:
        options = []
        if plan.ingredient_ids:
            options.append(record.active_ingredient_id.in_(plan.ingredient_ids))
        for inn in plan.ingredient_inns:
            options.append(_contains(record.active_ingredient_raw, inn))  # combination products
        for value in plan.ingredient_text:
            options += [
                _contains(record.product_name, value),
                _contains(record.brand_name, value),
                _contains(record.active_ingredient_raw, value),
            ]
        conditions.append(or_(*options))

    if f.dosage_forms:
        options = [record.dosage_form.in_(f.dosage_forms)]
        # A powder in a vial is both a lyophilised powder and a vial (EC-P2-12).
        for form in f.dosage_forms:
            for word in CONTAINER_FORMS.get(form, ()):
                options += [
                    _contains(record.strength_raw, word),
                    _contains(record.product_name, word),
                ]
        conditions.append(or_(*options))

    if plan.manufacturer_ids or plan.manufacturer_text:
        options = []
        if plan.manufacturer_ids:
            options.append(record.manufacturer_id.in_(plan.manufacturer_ids))
        for value in plan.manufacturer_text:
            options.append(_contains(record.firm_name_raw, value))
        conditions.append(or_(*options))

    if f.strength:
        pattern = strength_pattern(f.strength)
        conditions.append(
            record.strength_raw.regexp_match(pattern, flags="i") if pattern else false()
        )

    if f.approval_year_min is not None:
        conditions.append(record.approval_year >= f.approval_year_min)
    if f.approval_year_max is not None:
        conditions.append(record.approval_year <= f.approval_year_max)
    if f.origin and not skip_origin:
        conditions.append(record.origin == f.origin)
    if f.is_biosimilar is not None:
        conditions.append(record.is_biosimilar.is_(f.is_biosimilar))
    return conditions


def _ts_queries(plan: SearchPlan) -> tuple[Any, Any]:
    terms = " ".join(plan.query_terms)
    and_query = func.plainto_tsquery("english", terms)
    # Same lexemes joined with OR, for ranking: a partial match still scores.
    or_query = cast(func.replace(cast(and_query, Text), "&", "|"), TSQUERY)
    return and_query, or_query


def query_condition(plan: SearchPlan) -> ColumnElement[bool] | None:
    if not plan.has_query:
        return None
    and_query, _ = _ts_queries(plan)
    terms = " ".join(plan.query_terms)
    options: list[ColumnElement[bool]] = [
        ApprovalRecord.search_tsv.op("@@")(and_query),
        literal(terms).op("<%")(ApprovalRecord.product_name),  # trigram word similarity
    ]
    entity: list[ColumnElement[bool]] = []
    if plan.query_ingredient_ids:
        entity.append(ApprovalRecord.active_ingredient_id.in_(plan.query_ingredient_ids))
    if plan.query_cancer_types:
        entity.append(_cancer_type_exists(plan.query_cancer_types))
    if entity:
        # "pembrolizumab melanoma": records with both, not everything with either.
        options.append(and_(*entity))
    return or_(*options)


def score_expression(plan: SearchPlan) -> ColumnElement[float]:
    boosts: list[ColumnElement[float]] = []
    inn_ids = list(dict.fromkeys(plan.ingredient_ids + plan.query_ingredient_ids))
    if inn_ids:
        boosts.append(
            case((ApprovalRecord.active_ingredient_id.in_(inn_ids), INN_BOOST), else_=0.0)
        )
    types = list(dict.fromkeys(plan.filters.cancer_types + plan.query_cancer_types))
    if types:
        boosts.append(case((_cancer_type_exists(types), CANCER_TYPE_BOOST), else_=0.0))
    if plan.has_query:
        _, or_query = _ts_queries(plan)
        terms = " ".join(plan.query_terms)
        boosts.append(cast(func.ts_rank(ApprovalRecord.search_tsv, or_query), Float))
        boosts.append(cast(func.word_similarity(terms, ApprovalRecord.product_name), Float))
        if BIOSIMILAR_WORDS & set(plan.query_terms):
            boosts.append(
                case((ApprovalRecord.is_biosimilar.is_(True), BIOSIMILAR_BOOST), else_=0.0)
            )
    if not boosts:
        return cast(literal(0.0), Float)
    total = boosts[0]
    for boost in boosts[1:]:
        total = total + boost
    return total


def where_clause(plan: SearchPlan, *, skip_origin: bool = False) -> list[ColumnElement[bool]]:
    conditions = filter_conditions(plan, skip_origin=skip_origin)
    text_match = query_condition(plan)
    if text_match is not None:
        conditions.append(text_match)
    return conditions


def results_statement(plan: SearchPlan, *, limit: int, offset: int) -> Select[*tuple[Any, ...]]:
    score = score_expression(plan).label("score")
    return (
        select(
            ApprovalRecord,
            ActiveIngredient.inn,
            ActiveIngredient.drug_class,
            Manufacturer.canonical_name,
            SourceDocument.title,
            SourceDocument.url,
            score,
        )
        .outerjoin(ActiveIngredient, ActiveIngredient.id == ApprovalRecord.active_ingredient_id)
        .outerjoin(Manufacturer, Manufacturer.id == ApprovalRecord.manufacturer_id)
        .join(SourceDocument, SourceDocument.id == ApprovalRecord.source_document_id)
        .where(*where_clause(plan))
        .order_by(
            score.desc(),
            ApprovalRecord.approval_date.desc().nulls_last(),
            ApprovalRecord.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )


def count_statement(plan: SearchPlan) -> Select[*tuple[Any, ...]]:
    return select(func.count(ApprovalRecord.id)).where(*where_clause(plan))


def unknown_origin_statement(plan: SearchPlan) -> Select[*tuple[Any, ...]]:
    """Records an origin filter left out only because their origin is unknown (EC-P2-08)."""
    return select(func.count(ApprovalRecord.id)).where(
        *where_clause(plan, skip_origin=True), ApprovalRecord.origin == "unknown"
    )


@dataclass
class RetrievedRecord:
    record: ApprovalRecord
    inn: str | None
    drug_class: str | None
    manufacturer: str | None
    source_title: str | None
    source_url: str
    score: float
    cancer_types: list[str] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Retrieval:
    records: list[RetrievedRecord]
    total: int
    excluded_unknown_origin: int = 0


def cancer_types_for(session: Session, ids: list[int]) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {i: [] for i in ids}
    if ids:
        rows = session.execute(
            select(RecordCancerType.record_id, RecordCancerType.cancer_type)
            .where(RecordCancerType.record_id.in_(ids))
            .order_by(RecordCancerType.cancer_type)
        )
        for record_id, cancer_type in rows:
            found[record_id].append(cancer_type)
    return found


def alerts_for(
    session: Session, ids: list[int], min_confidence: float
) -> dict[int, list[dict[str, Any]]]:
    """NSQ alerts at or above the threshold (filled in Phase 4; rendered from the DB)."""
    found: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
    if not ids:
        return found
    rows = session.execute(
        select(RecordAlert.record_id, RecordAlert.match_confidence, NsqAlert, SourceDocument.url)
        .join(NsqAlert, NsqAlert.id == RecordAlert.alert_id)
        .join(SourceDocument, SourceDocument.id == NsqAlert.source_document_id)
        .where(RecordAlert.record_id.in_(ids), RecordAlert.match_confidence >= min_confidence)
        .order_by(NsqAlert.alert_month.desc())
    )
    for record_id, confidence, alert, url in rows:
        found[record_id].append(
            {
                "alert_month": alert.alert_month.isoformat(),
                "batch_number": alert.batch_number,
                "reason": alert.reason,
                "match_confidence": confidence,
                "source_url": url,
                "page": alert.page_number,
                "message": (
                    "A batch of this product from this manufacturer appeared in the CDSCO "
                    f"NSQ list for {alert.alert_month:%B %Y}. See the alert."
                ),
            }
        )
    return found


def retrieve(
    session: Session, plan: SearchPlan, *, limit: int, offset: int, alert_min: float
) -> Retrieval:
    rows = session.execute(results_statement(plan, limit=limit, offset=offset)).all()
    total = int(session.execute(count_statement(plan)).scalar_one())
    excluded = 0
    if plan.filters.origin:
        excluded = int(session.execute(unknown_origin_statement(plan)).scalar_one())
    records = [
        RetrievedRecord(
            record=row[0],
            inn=row.inn,
            drug_class=row.drug_class,
            manufacturer=row.canonical_name,
            source_title=row.title,
            source_url=row.url,
            score=float(row.score or 0.0),
        )
        for row in rows
    ]
    ids = [r.record.id for r in records]
    types = cancer_types_for(session, ids)
    alerts = alerts_for(session, ids, alert_min)
    for item in records:
        item.cancer_types = types[item.record.id]
        item.alerts = alerts[item.record.id]
    return Retrieval(records=records, total=total, excluded_unknown_origin=excluded)
