"""Structured and full-text retrieval (tasks P2.2 and P2.3, architecture.md §7.3).

Every value reaches PostgreSQL as a bound parameter; `%`, `_` and `\\` are escaped in
LIKE patterns (EC-P2-19). Within one filter, values are OR'ed; filters are AND'ed
(EC-P2-06).

Hybrid ranking (P3.2), when there is query text:
1. Candidates pass every filter and match the query by keyword (full-text, trigram on
   the product name, or a named INN / cancer type) or by meaning (cosine similarity of
   the record's embedding at or above `vector_min_similarity`, EC-P3A-11).
2. Each candidate gets a text rank (ts_rank + word_similarity) and a vector rank
   (distance), fused with Reciprocal Rank Fusion: 1/(60 + text_rank) + 1/(60 + vector_rank).
3. Boosts are then added: +1.0 if the record's INN was named (as INN or brand) in the
   query or filters, +0.5 if one of its cancer types was named, +0.5 if the query asks
   for biosimilars and the record is one.
`mode` = "keyword" or "vector" uses one half only, so evals can report each part.
Ties, and queries with no text, sort by approval date (newest first) then id, so pages
never repeat or skip records (EC-P2-01, EC-P2-23).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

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
RRF_K = 60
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
    # Semantic search (P3.2). Vectors are used only when all three are set.
    query_vector: list[float] | None = None
    embedding_model: str | None = None
    vector_min_similarity: float = 0.6
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid"
    # False when the parser turned the question into filters: the words then rank the
    # records but need not match ("BMS products" -> a manufacturer filter).
    text_required: bool = True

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


def boost_expression(plan: SearchPlan) -> ColumnElement[float]:
    """Exact-match boosts, added after fusion (architecture.md §7.3)."""
    boosts: list[ColumnElement[float]] = []
    inn_ids = list(dict.fromkeys(plan.ingredient_ids + plan.query_ingredient_ids))
    if inn_ids:
        boosts.append(
            case((ApprovalRecord.active_ingredient_id.in_(inn_ids), INN_BOOST), else_=0.0)
        )
    types = list(dict.fromkeys(plan.filters.cancer_types + plan.query_cancer_types))
    if types:
        boosts.append(case((_cancer_type_exists(types), CANCER_TYPE_BOOST), else_=0.0))
    if plan.has_query and BIOSIMILAR_WORDS & set(plan.query_terms):
        boosts.append(case((ApprovalRecord.is_biosimilar.is_(True), BIOSIMILAR_BOOST), else_=0.0))
    return _sum(boosts)


def _sum(parts: list[ColumnElement[float]]) -> ColumnElement[float]:
    if not parts:
        return cast(literal(0.0), Float)
    total = parts[0]
    for part in parts[1:]:
        total = total + part
    return total


def text_score_expression(plan: SearchPlan) -> ColumnElement[float]:
    _, or_query = _ts_queries(plan)
    terms = " ".join(plan.query_terms)
    return cast(func.ts_rank(ApprovalRecord.search_tsv, or_query), Float) + cast(
        func.word_similarity(terms, ApprovalRecord.product_name), Float
    )


def _vector_usable(plan: SearchPlan) -> bool:
    return (
        plan.mode != "keyword"
        and plan.has_query
        and plan.query_vector is not None
        and plan.embedding_model is not None
    )


def _vector_hit(plan: SearchPlan) -> tuple[ColumnElement[bool], ColumnElement[float]]:
    distance = ApprovalRecord.embedding.cosine_distance(plan.query_vector)
    hit = and_(
        # Vectors from another model are never compared (EC-P3A-13).
        ApprovalRecord.embedding_model == plan.embedding_model,
        ApprovalRecord.embedding.is_not(None),
        # Weak matches are not matches (EC-P3A-11).
        distance <= 1.0 - plan.vector_min_similarity,
    )
    return hit, distance


def candidates(plan: SearchPlan, *, skip_origin: bool = False) -> Any:
    """Records that pass the filters and match the query, with their part scores."""
    conditions = filter_conditions(plan, skip_origin=skip_origin)
    columns: list[Any] = [
        ApprovalRecord.id.label("id"),
        boost_expression(plan).label("boost"),
    ]
    text_match = query_condition(plan) if plan.mode != "vector" else None
    use_vector = _vector_usable(plan)
    matches: list[ColumnElement[bool]] = []
    if text_match is not None:
        matches.append(text_match)
        columns += [
            text_match.label("text_hit"),
            text_score_expression(plan).label("text_score"),
        ]
    else:
        columns += [false().label("text_hit"), cast(literal(0.0), Float).label("text_score")]
    if use_vector:
        vector_hit, distance = _vector_hit(plan)
        matches.append(vector_hit)
        columns += [vector_hit.label("vector_hit"), distance.label("distance")]
    else:
        columns += [false().label("vector_hit"), cast(literal(None), Float).label("distance")]
    if plan.has_query and plan.text_required:
        # A query with only vector mode and no usable vectors matches nothing.
        conditions.append(or_(*matches) if matches else false())
    return select(*columns).where(*conditions).subquery("candidates")


def ranked(plan: SearchPlan) -> Any:
    """Reciprocal Rank Fusion (k = 60) of the text and vector rankings, plus boosts."""
    c = candidates(plan)
    text_rank = case(
        (
            c.c.text_hit.is_(True),
            func.row_number().over(partition_by=c.c.text_hit, order_by=c.c.text_score.desc()),
        ),
        else_=None,
    )
    vector_rank = case(
        (
            c.c.vector_hit.is_(True),
            func.row_number().over(partition_by=c.c.vector_hit, order_by=c.c.distance.asc()),
        ),
        else_=None,
    )
    rrf = func.coalesce(1.0 / (RRF_K + text_rank), 0.0) + func.coalesce(
        1.0 / (RRF_K + vector_rank), 0.0
    )
    return select(
        c.c.id,
        c.c.text_hit,
        c.c.vector_hit,
        (rrf + c.c.boost).label("score"),
    ).subquery("ranked")


def results_statement(plan: SearchPlan, *, limit: int, offset: int) -> Select[*tuple[Any, ...]]:
    r = ranked(plan)
    return (
        select(
            ApprovalRecord,
            ActiveIngredient.inn,
            ActiveIngredient.drug_class,
            Manufacturer.canonical_name,
            SourceDocument.title,
            SourceDocument.url,
            r.c.score,
            r.c.text_hit,
            r.c.vector_hit,
        )
        .join(r, r.c.id == ApprovalRecord.id)
        .outerjoin(ActiveIngredient, ActiveIngredient.id == ApprovalRecord.active_ingredient_id)
        .outerjoin(Manufacturer, Manufacturer.id == ApprovalRecord.manufacturer_id)
        .join(SourceDocument, SourceDocument.id == ApprovalRecord.source_document_id)
        .order_by(
            r.c.score.desc(),
            ApprovalRecord.approval_date.desc().nulls_last(),
            ApprovalRecord.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )


def count_statement(plan: SearchPlan) -> Select[*tuple[Any, ...]]:
    c = candidates(plan)
    return select(func.count()).select_from(c)


def unknown_origin_statement(plan: SearchPlan) -> Select[*tuple[Any, ...]]:
    """Records an origin filter left out only because their origin is unknown (EC-P2-08)."""
    c = candidates(plan, skip_origin=True)
    return (
        select(func.count())
        .select_from(c)
        .join(ApprovalRecord, ApprovalRecord.id == c.c.id)
        .where(ApprovalRecord.origin == "unknown")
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
    matched_by: list[str] = field(default_factory=list)  # "text", "vector"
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
            matched_by=[
                name for name, hit in (("text", row.text_hit), ("vector", row.vector_hit)) if hit
            ],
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
