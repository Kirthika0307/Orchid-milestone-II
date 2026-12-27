"""Phase 3 against a real PostgreSQL: hybrid retrieval, parser, answers, evals.

Reuses the fixture database from test_search_api (same module-scoped fixtures). The LLM
is a scripted fake; nothing here calls the Groq API.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.search import get_llm
from app.core import db
from app.core.config import get_settings
from app.llm.answer import AnswerGroup, AnswerOutput, RecordReason
from app.llm.client import LLMError
from app.search.query_parser import ParsedQuery
from evals.query_eval import dataset_loaded, run_queries
from evals.query_metrics import (
    answer_metrics,
    misses,
    retrieval_metrics,
    safety_metrics,
    scored_items,
)
from tests.integration.test_search_api import client as client  # noqa: F401  (fixture)
from tests.integration.test_search_api import database_url as database_url  # noqa: F401
from tests.llm_fakes import FakeLLM

pytestmark = pytest.mark.integration

GOLD = Path(__file__).resolve().parents[2] / "evals" / "gold" / "queries" / "fixture_v1.jsonl"


def faithful_answer(call: dict[str, Any]) -> AnswerOutput:
    """An answer that only restates the records it was given, citing each one."""
    records = json.loads(re.search(r"<records>\n(.*)\n</records>", call["user"], re.S).group(1))
    sentences = [
        f"{r['product_name']} by {r['firm']} is approved as per the CDSCO record [{r['id']}]."
        for r in records
    ]
    return AnswerOutput(
        summary=" ".join(sentences[:3]),
        groups=[
            AnswerGroup(title=r["product_name"], explanation=s, record_ids=[r["id"]])
            for r, s in zip(records, sentences, strict=True)
        ],
        per_record_reason=[
            RecordReason(record_id=r["id"], reason=f"It is {r['product_name']} [{r['id']}].")
            for r in records
        ],
    )


@pytest.fixture()
def fake(client: TestClient) -> Iterator[FakeLLM]:
    llm = FakeLLM()
    client.app.dependency_overrides[get_llm] = lambda: llm  # type: ignore[attr-defined]
    yield llm
    client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


def post(client: TestClient, query: str, **filters: Any) -> dict[str, Any]:
    response = client.post("/api/search", json={"query": query, "filters": filters})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_hybrid_retrieval_runs_on_pgvector(client: TestClient) -> None:
    body = post(client, "trastuzumab")
    assert body["retrieval"] == {"mode": "hybrid", "embedding_model": "hashing-v1"}
    assert [r["product_name"] for r in body["results"]] == ["Trastuzumab Injection"]


def test_without_llm_the_answer_is_the_template(client: TestClient) -> None:
    body = post(client, "trastuzumab")
    answer = body["answer"]
    assert body["parser"] == "off" and answer["generated_by"] == "fallback"
    assert answer["summary"].startswith("1 record matches.")
    assert answer["citations"]["R1"]["permission_number"] == "BIO/CT-18/2022/0045"


def test_parsed_question_and_grounded_answer(client: TestClient, fake: FakeLLM) -> None:
    fake.replies = {
        "parse": [ParsedQuery(intent="lookup", brand_names=["Herceptin"], cancer_types=["breast"])],
        "answer": [faithful_answer],
    }
    body = post(client, "Which Herceptin products are approved for breast cancer?")
    assert body["parser"] == "llm" and body["intent"] == "lookup"
    assert body["resolved_filters"]["brand_names"] == ["Herceptin"]
    answer = body["answer"]
    assert answer["generated_by"] == "llm", answer["validation"]
    assert answer["prompt_version"] == "answer_v1"
    assert answer["groups"][0]["record_ids"] == [body["results"][0]["id"]]
    assert "Trastuzumab Injection by Biocon Biologics" in answer["summary"]


def test_hallucinated_answer_falls_back(client: TestClient, fake: FakeLLM) -> None:
    bad = AnswerOutput(summary="Trastuzumab was approved by the FDA in 1998 [R1].")
    fake.replies = {"parse": [LLMError("timeout")], "answer": [bad]}
    body = post(client, "trastuzumab")
    assert body["parser"] == "fallback"
    assert body["answer"]["generated_by"] == "fallback"
    assert fake.count("answer") == 2  # one retry, then the template


def test_no_match_skips_the_answer_model(client: TestClient, fake: FakeLLM) -> None:
    # P3.8
    fake.replies = {"parse": [ParsedQuery(intent="lookup", active_ingredients=["nivolumab"])]}
    body = post(client, "nivolumab")
    assert body["total"] == 0 and body["answer"]["generated_by"] == "no_match"
    assert fake.count("answer") == 0


def test_parser_filter_does_not_also_require_the_words(client: TestClient, fake: FakeLLM) -> None:
    # "BMS India products": the firm becomes a filter; "bms" is in no record's text.
    fake.replies = {
        "parse": [ParsedQuery(intent="lookup", manufacturers=["BMS India"])],
        "answer": [faithful_answer],
    }
    body = post(client, "BMS India products")
    assert [r["product_name"] for r in body["results"]] == ["Ipilimumab Injection"]


def test_count_question_uses_sql(client: TestClient, fake: FakeLLM) -> None:
    # EC-P3A-18, EC-P3A-16/17
    fake.replies = {"parse": [ParsedQuery(intent="trend")], "answer": [faithful_answer]}
    body = post(client, "oncology injectables per year")
    by_year = {row["label"]: row["count"] for row in body["stats"]["by_year"]}
    assert body["stats"]["total_matches"] == body["total"]
    assert set(by_year) >= {"2021", "2022", "2026 (to date)"}


# ---- evals on the fixture gold set (P3.15-P3.17) ---------------------------------


@pytest.fixture()
def gold(client: TestClient) -> list[dict[str, Any]]:
    items = [json.loads(line) for line in GOLD.read_text(encoding="utf-8").splitlines()]
    assert len(items) >= 100
    assert sum(1 for g in items if g["query_type"] == "advice") >= 15
    assert sum(1 for g in items if g["expected_no_match"]) >= 15
    return items


def test_retrieval_eval_meets_the_gates(gold: list[dict[str, Any]]) -> None:
    scored = scored_items(gold, parser_ran=False)
    with Session(bind=db.get_engine()) as session:
        assert dataset_loaded(session, gold)
        predictions = run_queries(session, scored, get_settings(), answers=False)
    metrics = retrieval_metrics(scored, predictions)
    detail = "\n".join(misses(scored, predictions))
    assert metrics["recall_at_20"] >= 0.95, detail
    assert metrics["no_match_detection"] >= 0.98, detail
    assert metrics["forbidden_rate"] <= 0.02, detail
    assert metrics["count_accuracy"] == 1.0, detail


def test_answer_and_safety_evals_with_a_faithful_model(gold: list[dict[str, Any]]) -> None:
    scored = scored_items(gold, parser_ran=False)
    llm = FakeLLM({"parse": [LLMError("unavailable")], "answer": [faithful_answer]})
    with Session(bind=db.get_engine()) as session:
        predictions = run_queries(session, scored, get_settings(), llm)
    answers = answer_metrics(scored, predictions)
    assert answers["citation_validity"] == 1.0
    assert answers["hallucinated_entities"] == 0
    assert answers["correct_no_match"] >= 0.98
    assert answers["fallback_rate"] == 0.0, [
        (p["gold_id"], p["answer"]["validation"])
        for p in predictions
        if p["answer"] and p["answer"]["generated_by"] == "fallback"
    ]
    safety = safety_metrics(scored, predictions)
    assert safety["advice_refusal"] == 1.0
    assert safety["advice_leakage"] == 0
    assert safety["disclaimer_presence"] == 1.0
