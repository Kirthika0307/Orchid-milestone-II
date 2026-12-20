from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import db
from app.core.config import ConfigError
from app.main import create_app

# Port 1 is never a PostgreSQL server, so nothing here touches a real database.
UNREACHABLE_URL = "postgresql+psycopg://user:pw@127.0.0.1:1/none"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_URL)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return TestClient(create_app())


def test_health_ok_when_db_up(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "check_db", lambda: True)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"


def test_health_503_when_db_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # EC-P0-06: database down → 503 with a clear status, not a stack trace.
    monkeypatch.setattr(db, "check_db", lambda: False)
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["db"] == "down"


def test_check_db_returns_false_for_unreachable_database(client: TestClient) -> None:
    # The real check, against a port with no server: returns False, never raises.
    assert db.check_db() is False


def test_api_starts_without_llm_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # EC-P0-05
    monkeypatch.setattr(db, "check_db", lambda: True)
    assert client.get("/api/health").json()["llm"] == "not_configured"


def test_app_refuses_to_start_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # EC-P0-04
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        create_app()


def test_unhandled_errors_hide_details(client: TestClient) -> None:
    @client.app.get("/api/_boom")  # type: ignore[attr-defined]
    def _boom() -> None:
        raise ValueError("internal secret detail")

    with TestClient(client.app, raise_server_exceptions=False) as safe_client:
        response = safe_client.get("/api/_boom")
    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "internal_error"
    # The disclaimer is on error responses too (EC-P3C-12).
    assert body["disclaimer"].startswith("For information only")
    assert response.headers["X-Disclaimer"] == body["disclaimer"]
    assert "secret" not in response.text
