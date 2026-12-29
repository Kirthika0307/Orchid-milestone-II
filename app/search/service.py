"""Search (tasks P2.5, P3.5-P3.9): parse, resolve names, retrieve, answer, assemble.

Flow for a question:
1. The parser model turns the question into filters (UI filters win). Without a
   model, or if it fails, the words are searched as they are (EC-P3A-01).
2. Names are resolved and the hybrid retriever ranks records (keyword + vector).
3. No records: the fixed no-match message, with no model call (P3.8).
   Otherwise the answer model writes a grounded, validated answer (P3.6-P3.13), or
   the template fallback is used.
Search works with no LLM key and no embedding model: `answer` is then the template
answer built from the records, and ranking uses keywords only.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dataset import current_dataset
from app.core.models import ApprovalRecord
from app.guardrails.disclaimer import DISCLAIMER, NOTICE
from app.llm.answer import (
    AnswerSettings,
    generate_answer,
    no_match_answer,
    out_of_scope_answer,
)
from app.llm.client import LLMClient
from app.search.filters import SearchFilters, SearchRequest
from app.search.query_parser import parse_query
from app.search.query_text import clean_query
from app.search.resolve import NameCatalog, ResolvedName, load_catalog
from app.search.retriever import (
    RetrievedRecord,
    SearchPlan,
    count_statement,
    retrieve,
)
from app.search.trends import stats as result_stats
from app.search.vocab import vocabulary
from ingestion.embeddings import try_load_embedder

logger = logging.getLogger(__name__)
ANSWER_CANDIDATES = 60  # ranked records read for the prompt, before deduplication
SUBJECT_FIELDS = (
    "active_ingredients",
    "brand_names",
    "manufacturers",
    "cancer_types",
    "product_categories",
)

NO_MATCH_MESSAGE = (
    "No matching CDSCO approval was found for this search. This does not mean that no such "
    "product is approved: the records here cover only the CDSCO lists that have been loaded."
)
RECENT_HINT = (
    "Showing the most recent oncology approvals. Add a search term or filters to narrow the list."
)


def build_plan(
    request: SearchRequest, catalog: NameCatalog
) -> tuple[SearchPlan, list[ResolvedName], list[str]]:
    filters = request.filters
    cleaned = clean_query(request.query)
    plan = SearchPlan(filters=filters, query_text=cleaned.text, query_terms=cleaned.terms)
    resolved: list[ResolvedName] = []

    for value in [*filters.active_ingredients, *filters.brand_names]:
        name = catalog.resolve_ingredient(value)
        resolved.append(name)
        if name.status == "resolved" and name.ids:
            plan.ingredient_ids += name.ids
            plan.ingredient_inns += name.names
        elif name.status == "resolved" and name.names:
            plan.ingredient_text += name.names  # known INN, not yet in any record
        else:
            plan.ingredient_text.append(value)

    for value in filters.manufacturers:
        name = catalog.resolve_manufacturer(value)
        resolved.append(name)
        if name.status == "resolved":
            plan.manufacturer_ids += name.ids
        else:
            plan.manufacturer_text.append(value)

    if cleaned.text:
        plan.query_ingredient_ids = catalog.ingredients_in_text(cleaned.text)
        plan.query_cancer_types = catalog.cancer_types_in_text(
            cleaned.text, vocabulary().cancer_type_synonyms
        )
        hint = catalog.dictionary.resolve(cleaned.text)
        if hint.ambiguous and not plan.query_ingredient_ids:
            cleaned.notices.append(f"Did you mean {' or '.join(hint.ambiguous)}?")

    plan.ingredient_ids = list(dict.fromkeys(plan.ingredient_ids))
    plan.ingredient_inns = list(dict.fromkeys(plan.ingredient_inns))
    plan.manufacturer_ids = list(dict.fromkeys(plan.manufacturer_ids))
    return plan, resolved, cleaned.notices


def _label(value: str | None) -> str:
    return (value or "").replace("_", " ")


def match_reason(item: RetrievedRecord, plan: SearchPlan) -> str:
    record, f = item.record, plan.filters
    parts: list[str] = []
    named_inns = set(plan.ingredient_ids) | set(plan.query_ingredient_ids)
    if record.active_ingredient_id in named_inns and item.inn:
        parts.append(f"Active ingredient {item.inn}")
    types = [
        t for t in item.cancer_types if t in set(f.cancer_types) | set(plan.query_cancer_types)
    ]
    if types:
        parts.append("Cancer type " + ", ".join(_label(t) for t in types))
    if f.product_categories:
        hits = [
            c
            for c in f.product_categories
            if c in (record.product_category, item.drug_class)
            or (c == "biosimilar" and record.is_biosimilar)
        ]
        if hits:
            parts.append("Category " + ", ".join(_label(c) for c in hits))
    if record.is_biosimilar and (f.is_biosimilar or "biosimilar" in f.product_categories):
        parts.append("marked as a similar biologic")
    if record.manufacturer_id in set(plan.manufacturer_ids) and item.manufacturer:
        parts.append(f"Manufacturer {item.manufacturer}")
    if f.dosage_forms:
        parts.append(f"Dosage form {_label(record.dosage_form) or 'as listed'}")
    if f.strength:
        parts.append(f"Strength {record.strength_raw}")
    if f.approval_year_min is not None or f.approval_year_max is not None:
        parts.append(f"Approved in {record.approval_year}")
    if f.origin:
        parts.append(f"{record.origin.capitalize()}")
    if plan.has_query and not parts:
        parts.append("Matches your search words")
    if record.oncology_role == "supportive":
        parts.append("Supportive care product (not a cancer treatment itself)")
    if not parts:
        return "Recent oncology approval."
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


def source_link(url: str, page: int | None) -> str:
    return f"{url}#page={page}" if page else url


def serialise(item: RetrievedRecord, plan: SearchPlan | None = None) -> dict[str, Any]:
    r = item.record
    return {
        "id": r.id,
        "product_name": r.product_name,
        "brand_name": r.brand_name,
        "active_ingredient": item.inn or r.active_ingredient_raw,
        "active_ingredient_raw": r.active_ingredient_raw,
        "raw_text": r.raw_text,
        "category": r.product_category,
        "is_biosimilar": r.is_biosimilar,
        "is_originator": r.is_originator,
        "oncology_role": r.oncology_role,
        "cancer_types": item.cancer_types,
        "indication": r.indication,
        "dosage_form": r.dosage_form,
        "strength": r.strength_raw,
        "route": r.route,
        "manufacturer": item.manufacturer or r.firm_name_raw,
        "firm_name_raw": r.firm_name_raw,
        "origin": r.origin,
        "approval_date": r.approval_date.isoformat() if r.approval_date else None,
        "approval_year": r.approval_year,
        "permission_number": r.permission_number,
        "source": {
            "document_id": r.source_document_id,
            "title": item.source_title,
            "url": item.source_url,
            "page": r.page_number,
            "link": source_link(item.source_url, r.page_number),
        },
        "match_reason": match_reason(item, plan) if plan else None,
        "alerts": item.alerts,
    }


def coverage(session: Session) -> dict[str, int | None]:
    low, high = session.execute(
        select(
            func.min(ApprovalRecord.approval_year), func.max(ApprovalRecord.approval_year)
        ).where(ApprovalRecord.is_oncology.is_(True))
    ).one()
    return {"year_min": low, "year_max": high}


def _is_empty(request: SearchRequest, plan: SearchPlan) -> bool:
    return not plan.has_query and request.filters == SearchFilters()


def _add_vector(plan: SearchPlan, text: str, settings: Settings) -> None:
    if not plan.has_query or settings.embedding_backend == "none":
        return
    embedder = try_load_embedder(
        settings.embedding_backend, settings.embedding_model, settings.embedding_dim
    )
    if embedder is None:
        return
    try:
        plan.query_vector = embedder.embed_query(text)
    except Exception:
        logger.exception("query embedding failed; keyword search only")
        return
    plan.embedding_model = embedder.name
    plan.vector_min_similarity = settings.vector_min_similarity


def _known_names(catalog: NameCatalog) -> tuple[list[str], list[str]]:
    names = (
        set(catalog.ingredient_names) | set(catalog.dictionary.brands) | set(catalog.record_brands)
    )
    return sorted(names), sorted(set(catalog.manufacturers.values()))


def search(
    session: Session,
    request: SearchRequest,
    settings: Settings,
    llm: LLMClient | None = None,
    *,
    today: date | None = None,
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid",
) -> dict[str, Any]:
    today = today or date.today()
    catalog = load_catalog(session, settings.config_dir.resolve())
    vocab = vocabulary()
    question = request.query.strip()
    parsed = parse_query(
        clean_query(question).text if question else "",
        request.filters,
        client=llm,
        model=settings.groq_query_model,
        timeout_s=settings.llm_parser_timeout_s,
        catalog=catalog,
        vocab=vocab,
        today=today,
    )
    # The question's subject became a filter, so its words need not match as well.
    # A count or trend question ("oncology injectables per year") describes the tally it
    # wants, not words that appear in the records.
    from_question = parsed.names_from_question or (
        parsed.parser == "llm"
        and (
            parsed.intent in ("count", "trend")
            or any(
                getattr(parsed.filters, name) != getattr(request.filters, name)
                for name in SUBJECT_FIELDS
            )
        )
    )
    request = request.model_copy(update={"filters": parsed.filters})
    plan, resolved, notices = build_plan(request, catalog)
    plan.text_required = not from_question
    plan.mode = mode
    notices = parsed.notices + notices
    _add_vector(plan, parsed.semantic_query or plan.query_text, settings)
    page_size = min(request.page_size, settings.ui_max_results)
    found = retrieve(
        session,
        plan,
        limit=page_size,
        offset=(request.page - 1) * page_size,
        alert_min=settings.nsq_match_min / 100,
    )
    notices += [n.note for n in resolved if n.note]
    suggestions = [s for n in resolved for s in n.suggestions]
    span = coverage(session)

    if _is_empty(request, plan):
        notices.append(RECENT_HINT)
    if found.excluded_unknown_origin:
        notices.append(
            f"{found.excluded_unknown_origin} matching records were left out because the CDSCO "
            "list does not say whether they are imported or made in India."
        )

    no_match: dict[str, Any] | None = None
    if found.total == 0:
        no_match = {"message": NO_MATCH_MESSAGE, "suggestions": _no_match_hints(request.filters)}
        f = request.filters
        low, high = span["year_min"], span["year_max"]
        if (
            low is not None
            and high is not None
            and (
                (f.approval_year_min is not None and f.approval_year_min > high)
                or (f.approval_year_max is not None and f.approval_year_max < low)
            )
        ):
            notices.append(f"The loaded CDSCO records cover approvals from {low} to {high}.")
        if not f.include_non_oncology:
            wider = replace(plan, filters=f.model_copy(update={"include_non_oncology": True}))
            others = int(session.execute(count_statement(wider)).scalar_one())
            if others:
                notices.append(
                    "This assistant covers oncology products only. "
                    f"{others} non-oncology record(s) matched and are not shown."
                )

    advice = parsed.intent == "medical_advice"
    answer: dict[str, Any] | None = None
    stats: dict[str, Any] = {"total_matches": found.total, "shown": 0}
    if request.include_answer and parsed.intent == "out_of_scope":
        answer = out_of_scope_answer()
        stats = {"total_matches": 0, "shown": 0}
    elif request.include_answer and plan.has_query:
        if found.total == 0:
            answer = no_match_answer(advice=advice)
        else:
            stats = result_stats(
                session,
                plan,
                total=found.total,
                shown=0,
                intent=parsed.intent,
                today=today,
                coverage=span,
            )
            top = (
                found
                if request.page == 1 and page_size >= ANSWER_CANDIDATES
                else retrieve(
                    session,
                    plan,
                    limit=ANSWER_CANDIDATES,
                    offset=0,
                    alert_min=settings.nsq_match_min / 100,
                )
            )
            names, firms = _known_names(catalog)
            result = generate_answer(
                client=llm,
                question=plan.query_text,
                filters=request.filters.model_dump(exclude_defaults=True),
                items=top.records,
                stats=stats,
                settings=AnswerSettings(
                    model=settings.groq_answer_model,
                    max_records=settings.prompt_max_records,
                    max_tokens=settings.llm_answer_max_tokens,
                    effort=settings.llm_answer_effort,
                    timeout_s=settings.llm_answer_timeout_s,
                    server_fallback=settings.llm_server_fallback,
                ),
                known_names=names,
                known_firms=firms,
                advice=advice,
            )
            answer = result.body
            stats["shown"] = answer["shown"]

    dataset = current_dataset(session)
    resolved_filters = request.filters.model_dump(exclude_defaults=True)
    if resolved:
        resolved_filters["names"] = [n.as_dict() for n in resolved]
    if plan.query_ingredient_ids or plan.query_cancer_types:
        inns = sorted(n for n, i in catalog.inn_ids.items() if i in plan.query_ingredient_ids)
        resolved_filters["from_query"] = {
            "active_ingredients": inns,
            "cancer_types": plan.query_cancer_types,
        }

    return {
        "dataset_version": dataset.dataset_version,
        "data_as_of": dataset.data_as_of,
        "intent": parsed.intent,
        "parser": parsed.parser,
        "query": plan.query_text,
        "resolved_filters": resolved_filters,
        "answer": answer,
        "stats": stats,
        "retrieval": {
            "mode": "hybrid" if plan.query_vector is not None else "keyword",
            "embedding_model": plan.embedding_model,
        },
        "results": [serialise(item, plan) for item in found.records],
        "total": found.total,
        "page": request.page,
        "page_size": page_size,
        "no_match": no_match,
        "notices": list(dict.fromkeys(notices)),
        "suggestions": suggestions,
        "coverage": span,
        "disclaimer": DISCLAIMER,
        "notice": NOTICE,
    }


def _no_match_hints(filters: SearchFilters) -> list[str]:
    applied = [
        name.replace("_", " ")
        for name, value in filters.model_dump(exclude_defaults=True).items()
        if name not in ("include_supportive", "include_non_oncology")
    ]
    if not applied:
        return ["Try a different drug, brand or cancer name."]
    return [f"Try removing the {name} filter." for name in applied]
