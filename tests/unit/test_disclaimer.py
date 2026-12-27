"""The disclaimer on every response (task P2.9), without a database."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from app.api import search as search_api
from app.core import db
from app.core.dataset import DatasetInfo
from app.guardrails.disclaimer import (
    DISCLAIMER,
    NOTICE,
    DisclaimerMiddleware,
    strip_model_disclaimers,
)
from app.main import create_app

UNREACHABLE_URL = "postgresql+psycopg://user:pw@127.0.0.1:1/none"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_URL)
    monkeypatch.setattr(db, "check_db", lambda: True)
    app = create_app()

    def no_session() -> Any:
        yield None

    app.dependency_overrides[db.get_session] = no_session
    return TestClient(app, raise_server_exceptions=False)


def _check(response: Any) -> dict[str, Any]:
    assert response.headers["X-Disclaimer"] == DISCLAIMER
    body: dict[str, Any] = response.json()
    assert body["disclaimer"] == DISCLAIMER and body["notice"] == NOTICE
    return body


def test_health_has_disclaimer(client: TestClient) -> None:
    assert _check(client.get("/api/health"))["status"] == "ok"


def test_search_has_disclaimer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "current_dataset", lambda session: DatasetInfo(None, None))
    monkeypatch.setattr(
        search_api.service, "search", lambda session, request, settings, llm=None: {"total": 0}
    )
    assert _check(client.post("/api/search", json={"query": "x"}))["total"] == 0


@pytest.mark.parametrize(
    ("method", "path", "payload", "status"),
    [
        ("post", "/api/search", {"filters": {"cancer_types": ["brian"]}}, 422),
        (
            "post",
            "/api/search",
            {"filters": {"approval_year_min": 2025, "approval_year_max": 2021}},
            422,
        ),
        ("get", "/api/records/not-a-number", None, 422),  # EC-P2-22
        ("get", "/api/records/0", None, 422),
        ("get", "/api/nowhere", None, 404),
    ],
)
def test_error_responses_have_disclaimer(
    client: TestClient, method: str, path: str, payload: Any, status: int
) -> None:
    response = client.request(method.upper(), path, json=payload)
    assert response.status_code == status
    _check(response)


def test_unknown_filter_error_lists_valid_values(client: TestClient) -> None:
    response = client.post("/api/search", json={"filters": {"cancer_types": ["brian"]}})
    assert "breast" in response.text


def test_server_error_has_disclaimer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: Any) -> Any:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(search_api.service, "search", boom)
    response = client.post("/api/search", json={})
    assert response.status_code == 500 and "secret" not in response.text
    _check(response)


def test_openapi_body_is_left_alone_but_has_header(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert "disclaimer" not in response.json()
    assert response.headers["X-Disclaimer"] == DISCLAIMER


def test_non_json_and_list_responses() -> None:
    app = FastAPI()
    app.add_middleware(DisclaimerMiddleware)

    @app.get("/text")
    def text() -> PlainTextResponse:
        return PlainTextResponse("a,b\n")

    @app.get("/list")
    def listing() -> list[int]:
        return [1, 2]

    test = TestClient(app)
    response = test.get("/text")
    assert response.text == "a,b\n" and response.headers["X-Disclaimer"] == DISCLAIMER
    body = test.get("/list").json()
    assert body["data"] == [1, 2] and body["disclaimer"] == DISCLAIMER


def test_model_written_disclaimers_are_removed() -> None:
    # EC-P3C-13
    text = "Three records match [R1]. This is not medical advice. Consult your doctor."
    assert strip_model_disclaimers(text) == "Three records match [R1]."
