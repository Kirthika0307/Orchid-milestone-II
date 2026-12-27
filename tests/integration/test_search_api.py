"""Search API against a real PostgreSQL (task P2.11): fixture ingest, then API calls.

Database: TEST_DATABASE_URL if set (CI sets it). Otherwise a throwaway pgvector
container via Testcontainers, when Docker is available. Otherwise skipped.
The database is EMPTIED first: never point TEST_DATABASE_URL at data you want to keep.
"""

from __future__ import annotations

import os
import statistics
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core import db
from app.core.config import get_settings
from app.guardrails.disclaimer import DISCLAIMER
from app.main import create_app
from app.search import resolve
from ingestion.embeddings import HashingEmbedder, embed_records
from ingestion.pipeline import run_database
from tests.unit.test_pipeline import write_fixture

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
TABLES = (
    "record_alerts, record_cancer_types, review_queue, approval_records, nsq_alerts,"
    " source_documents, manufacturers, active_ingredients, dataset_versions"
)


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if url:
        yield url
        return
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        pytest.skip("TEST_DATABASE_URL is not set and testcontainers is not installed")
    try:
        container = PostgresContainer("pgvector/pgvector:pg16", driver="psycopg").start()
    except Exception as exc:  # no Docker daemon
        pytest.skip(f"TEST_DATABASE_URL is not set and Docker is unavailable: {exc}")
    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture(scope="module")
def client(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    saved = {k: os.environ.get(k) for k in ("DATABASE_URL", "APP_ENV_FILE", "EMBEDDING_BACKEND")}
    os.environ["DATABASE_URL"] = database_url
    os.environ["APP_ENV_FILE"] = ""
    # Dependency-free vectors, so the hybrid (pgvector) path runs in CI.
    os.environ["EMBEDDING_BACKEND"] = "hashing"
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    resolve._cache.clear()

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    engine.dispose()

    tmp = tmp_path_factory.mktemp("search")
    write_fixture(tmp / "fixtures")
    summary = run_database(
        config_dir=ROOT / "config",
        fixtures_dir=tmp / "fixtures",
        storage_dir=tmp / "raw",
        source_ids=["ct18_rdna"],
        offline=True,
        reprocess=False,
        today=date(2026, 12, 20),
    ).as_dict()
    assert summary["records"] == 4, summary
    with Session(bind=db.get_engine()) as session:
        assert embed_records(session, HashingEmbedder()) == 4

    with TestClient(create_app()) as test_client:
        yield test_client

    db.get_engine().dispose()
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()


def search(client: TestClient, query: str = "", **filters: Any) -> dict[str, Any]:
    response = client.post("/api/search", json={"query": query, "filters": filters})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["disclaimer"] == DISCLAIMER
    return body


def names(body: dict[str, Any]) -> list[str]:
    return [r["product_name"] for r in body["results"]]


# ---- response shape -----------------------------------------------------------


def test_empty_search_lists_recent_oncology_approvals(client: TestClient) -> None:
    # EC-P2-01; the insulin record is not oncology and is not shown.
    body = search(client)
    assert names(body) == [
        "Bevacizumab Injection",
        "Trastuzumab Injection",
        "Ipilimumab Injection",
    ]
    assert body["total"] == 3 and body["answer"] is None
    assert body["dataset_version"] and body["data_as_of"]
    assert any("most recent" in n for n in body["notices"])


def test_result_cards_have_every_required_field(client: TestClient) -> None:
    card = next(
        r for r in search(client)["results"] if r["product_name"] == "Trastuzumab Injection"
    )
    assert card["active_ingredient"] == "trastuzumab"
    assert card["indication"] == "HER2-positive metastatic breast cancer"
    assert card["strength"] == "440 mg lyophilised powder"
    assert card["approval_date"] == "2022-08-05"
    assert card["permission_number"] == "BIO/CT-18/2022/0045"
    assert card["manufacturer"] and card["origin"] and "category" in card
    assert card["source"]["link"].endswith("#page=1")
    assert card["match_reason"]


# ---- each filter alone ----------------------------------------------------------


def test_cancer_type_filter(client: TestClient) -> None:
    assert names(search(client, cancer_types=["breast cancer"])) == ["Trastuzumab Injection"]
    assert names(search(client, cancer_types=["melanoma"])) == ["Ipilimumab Injection"]


def test_category_filter(client: TestClient) -> None:
    body = search(client, product_categories=["monoclonal_antibody"])
    assert "Trastuzumab Injection" in names(body)
    assert "Ipilimumab Injection" not in names(body)  # immunotherapy


def test_ingredient_brand_and_typo_filters(client: TestClient) -> None:
    assert names(search(client, active_ingredients=["trastuzumab"])) == ["Trastuzumab Injection"]
    brand = search(client, brand_names=["Herceptin"])  # EC-P2-16
    assert names(brand) == ["Trastuzumab Injection"]
    assert any("searched by ingredient" in n for n in brand["notices"])
    typo = search(client, active_ingredients=["trastuzamab"])  # EC-P2-14
    assert names(typo) == ["Trastuzumab Injection"]
    assert "Showing results for trastuzumab." in typo["notices"]


def test_dosage_form_and_strength_filters(client: TestClient) -> None:
    assert "Ipilimumab Injection" in names(search(client, dosage_forms=["vial"]))  # EC-P2-12
    assert names(search(client, strength="440 mg")) == ["Trastuzumab Injection"]  # EC-P2-13


def test_manufacturer_filter(client: TestClient) -> None:
    body = search(client, manufacturers=["Biocon Biologics"])
    assert names(body) == ["Trastuzumab Injection"]  # the Biocon insulin is not oncology


def test_year_range_filters(client: TestClient) -> None:
    both = search(client, approval_year_min=2021, approval_year_max=2022)
    assert names(both) == ["Trastuzumab Injection", "Ipilimumab Injection"]
    assert names(search(client, approval_year_min=2023)) == ["Bevacizumab Injection"]  # EC-P2-05
    assert names(search(client, approval_year_max=2021)) == ["Ipilimumab Injection"]


def test_origin_filter(client: TestClient) -> None:
    assert "Ipilimumab Injection" in names(search(client, origin="imported"))


# ---- combinations and edge cases -------------------------------------------------


def test_filters_combine_with_and(client: TestClient) -> None:
    body = search(client, cancer_types=["breast"], approval_year_min=2021, strength="440mg")
    assert names(body) == ["Trastuzumab Injection"]
    # EC-P2-06: OR within one filter.
    two = search(client, cancer_types=["breast", "melanoma"])
    assert set(names(two)) == {"Trastuzumab Injection", "Ipilimumab Injection"}


def test_no_match_says_so_with_hints(client: TestClient) -> None:
    # EC-P2-02
    body = search(client, cancer_types=["breast"], approval_year_min=2025)
    assert body["total"] == 0 and body["results"] == []
    assert body["no_match"]["message"].startswith("No matching CDSCO approval was found")
    assert body["no_match"]["suggestions"]
    assert body["resolved_filters"]["cancer_types"] == ["breast"]


def test_year_range_outside_dataset(client: TestClient) -> None:
    # EC-P2-04
    body = search(client, approval_year_min=1990, approval_year_max=1995)
    assert body["total"] == 0
    assert any("cover approvals from 2021 to 2026" in n for n in body["notices"])


def test_reversed_year_range_is_422_with_disclaimer(client: TestClient) -> None:
    response = client.post(
        "/api/search", json={"filters": {"approval_year_min": 2025, "approval_year_max": 2021}}
    )
    assert response.status_code == 422 and response.json()["disclaimer"] == DISCLAIMER


def test_free_text_brand_and_entities(client: TestClient) -> None:
    assert names(search(client, "Herceptin"))[0] == "Trastuzumab Injection"
    assert names(search(client, "Which drugs are approved for melanoma?")) == [
        "Ipilimumab Injection"
    ]
    assert names(search(client, "bevacizumab"))[0] == "Bevacizumab Injection"


def test_non_oncology_query_explains_scope(client: TestClient) -> None:
    # EC-P2-10
    body = search(client, "insulin glargine")
    assert body["total"] == 0
    assert any("oncology products only" in n for n in body["notices"])


def test_hostile_query_is_harmless(client: TestClient) -> None:
    # EC-P2-19
    body = search(client, "'; DROP TABLE approval_records; -- 50%_\\", manufacturers=["%_"])
    assert body["total"] == 0
    assert search(client)["total"] == 3  # the table is still there


def test_paging_is_stable(client: TestClient) -> None:
    # EC-P2-23
    seen = []
    for page in (1, 2, 3):
        response = client.post("/api/search", json={"page": page, "page_size": 1})
        body = response.json()
        assert body["total"] == 3 and len(body["results"]) == 1
        seen.append(body["results"][0]["id"])
    assert len(set(seen)) == 3


# ---- other endpoints ---------------------------------------------------------------


def test_record_detail_has_provenance(client: TestClient) -> None:
    record_id = search(client, active_ingredients=["trastuzumab"])["results"][0]["id"]
    body = client.get(f"/api/records/{record_id}").json()
    assert body["disclaimer"] == DISCLAIMER
    assert body["raw_text"] and body["source"]["page"] == 1
    assert body["source"]["link"].endswith("#page=1")
    assert body["source"]["sha256"] and body["source"]["fetched_at"]
    assert body["tag"]["method"] == "rule"


def test_missing_record_is_404_with_disclaimer(client: TestClient) -> None:
    # EC-P2-22
    response = client.get("/api/records/999999")
    assert response.status_code == 404 and response.json()["disclaimer"] == DISCLAIMER


def test_facets(client: TestClient) -> None:
    body = client.get("/api/facets").json()
    cancer = {f["value"]: f["count"] for f in body["cancer_types"]}
    assert cancer["breast"] == 1 and cancer["melanoma_skin"] == 1
    assert body["coverage"] == {"year_min": 2021, "year_max": 2026}
    assert "breast" in body["valid_values"]["cancer_types"]
    every = client.get("/api/facets", params={"include_non_oncology": True}).json()
    assert sum(y["count"] for y in every["approval_years"]) == 4


def test_sources(client: TestClient) -> None:
    body = client.get("/api/sources").json()
    assert body["total"] == 1
    source = body["sources"][0]
    assert source["source_id"] == "ct18_rdna" and source["fetched_at"]
    assert (source["records"], source["oncology_records"]) == (4, 3)


def test_every_endpoint_carries_the_disclaimer(client: TestClient) -> None:
    record_id = search(client)["results"][0]["id"]
    responses = [
        client.get("/api/health"),
        client.post("/api/search", json={}),
        client.post("/api/search", json={"filters": {"cancer_types": ["nope"]}}),
        client.get(f"/api/records/{record_id}"),
        client.get("/api/records/999999"),
        client.get("/api/records/abc"),
        client.get("/api/facets"),
        client.get("/api/sources"),
        client.get("/api/export.csv"),
    ]
    for response in responses:
        assert response.headers["X-Disclaimer"] == DISCLAIMER, response.request.url
        if response.headers.get("content-type", "").startswith("application/json"):
            assert response.json()["disclaimer"] == DISCLAIMER, response.request.url


def test_csv_export_has_disclaimer_required_fields_and_filters(client: TestClient) -> None:
    response = client.get(
        "/api/export.csv",
        params=[
            ("active_ingredients", "trastuzumab"),
            ("approval_year_min", "2020"),
            ("approval_year_max", "2023"),
        ],
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["X-Disclaimer"] == DISCLAIMER
    rows = response.text.splitlines()
    assert rows[0] == f"Disclaimer,{DISCLAIMER}"
    assert "Product name" in rows[3]
    assert "Trastuzumab Injection" in response.text
    assert "Bevacizumab Injection" not in response.text


def test_trends_include_category_stacks(client: TestClient) -> None:
    response = client.get("/api/trends")
    assert response.status_code == 200
    body = response.json()
    assert body["by_year_category"]
    assert sum(row["count"] for row in body["by_year_category"]) == 3


def test_search_latency(client: TestClient) -> None:
    # A smoke check on the fixture; scripts/bench_search.py measures the full dataset.
    queries = [{"query": "trastuzumab"}, {"filters": {"cancer_types": ["breast"]}}, {}]
    timings = []
    for _ in range(10):
        for payload in queries:
            start = time.perf_counter()
            client.post("/api/search", json=payload)
            timings.append(time.perf_counter() - start)
    p95 = statistics.quantiles(timings, n=20)[-1]
    assert p95 < 0.3, f"p95 {p95 * 1000:.0f} ms"
