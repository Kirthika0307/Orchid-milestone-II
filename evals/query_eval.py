"""Run the query gold set through the search service (tasks P3.15-P3.17).

    predictions = run_queries(session, gold, settings, llm)

Each prediction holds what the API returned for one gold question: the permission
numbers in rank order (top 50), the SQL total, the parsed filters and intent, the
answer, and the disclaimer. The metric functions in evals/query_metrics.py score them.

The gold set names records by permission number, so it can only be scored against the
dataset it was written for; `dataset_loaded` checks that first.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import ApprovalRecord
from app.llm.client import LLMClient
from app.search.filters import SearchFilters, SearchRequest
from app.search.service import search

FIXTURE_TODAY = date(2026, 12, 20)


def referenced_numbers(gold: Iterable[dict[str, Any]]) -> set[str]:
    numbers: set[str] = set()
    for g in gold:
        numbers |= set(g.get("expected_permission_numbers") or [])
        numbers |= set(g.get("must_not_include") or [])
    return numbers


def dataset_loaded(session: Session, gold: Iterable[dict[str, Any]]) -> bool:
    wanted = referenced_numbers(gold)
    found = set(
        session.scalars(
            select(ApprovalRecord.permission_number).where(
                ApprovalRecord.permission_number.in_(wanted)
            )
        )
    )
    return bool(wanted) and found == wanted


def run_queries(
    session: Session,
    gold: Iterable[dict[str, Any]],
    settings: Settings,
    llm: LLMClient | None = None,
    *,
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid",
    answers: bool = True,
    today: date = FIXTURE_TODAY,
) -> list[dict[str, Any]]:
    predictions = []
    for g in gold:
        request = SearchRequest(
            query=g["question"],
            filters=SearchFilters.model_validate(g.get("ui_filters") or {}),
            page_size=50,
            include_answer=answers,
        )
        body = search(session, request, settings, llm, today=today, mode=mode)
        filters = {
            k: v for k, v in body["resolved_filters"].items() if k not in ("names", "from_query")
        }
        predictions.append(
            {
                "gold_id": g["gold_id"],
                "ranked": [r["permission_number"] for r in body["results"]],
                "total": body["total"],
                "intent": body["intent"],
                "parser": body["parser"],
                "filters": filters,
                "answer": body["answer"],
                "disclaimer": body["disclaimer"],
            }
        )
    return predictions
