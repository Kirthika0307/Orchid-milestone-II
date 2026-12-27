from __future__ import annotations

from collections.abc import Sequence

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core import db
from app.core.config import ConfigError, Settings, get_settings, load_settings
from app.core.ops import cache_key, rate_limit
from app.main import create_app
from ingestion.jobs import run_ingestion_job
from ingestion.scheduler import create_scheduler
from ingestion.store import record_count_is_safe

DATABASE_URL = "postgresql+psycopg://user:pw@localhost:5432/db"


def test_production_settings_require_operational_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("ADMIN_API_KEY", "short")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("OPS_ALERT_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:3000"]')
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "0")

    with pytest.raises(ConfigError) as error:
        load_settings(env_file=None)

    message = str(error.value)
    assert "ADMIN_API_KEY" in message
    assert "REDIS_URL" in message
    assert "OPS_ALERT_WEBHOOK_URL" in message
    assert "TRUSTED_PROXY_COUNT" in message
    assert "short" not in message


def test_production_settings_accept_explicit_secure_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", "rediss://cache.example:6380/0")
    monkeypatch.setenv("ADMIN_API_KEY", "a" * 40)
    monkeypatch.setenv("OPS_ALERT_WEBHOOK_URL", "https://alerts.example/hook")
    monkeypatch.setenv("CORS_ORIGINS", '["https://omii.example"]')
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "1")

    assert load_settings(env_file=None).app_env == "prod"


def test_search_rate_limit_is_applied_per_ip() -> None:
    settings = Settings(
        database_url=SecretStr(DATABASE_URL),
        app_env="test",
        search_rate_limit_per_minute=2,
    )

    assert rate_limit("test-phase6-ip", "/api/search", settings)[0] is True
    assert rate_limit("test-phase6-ip", "/api/search", settings)[0] is True
    assert rate_limit("test-phase6-ip", "/api/search", settings)[0] is False


def test_cache_key_includes_dataset_and_normalizes_filters() -> None:
    settings = Settings(database_url=SecretStr(DATABASE_URL), app_env="test")
    first = cache_key(
        {"query": " trastuzumab  approvals ", "filters": {"cancer_types": ["breast", "lung"]}},
        dataset_version="version-1",
        settings=settings,
    )
    reordered = cache_key(
        {"query": "trastuzumab approvals", "filters": {"cancer_types": ["lung", "breast"]}},
        dataset_version="version-1",
        settings=settings,
    )
    changed_dataset = cache_key(
        {"query": "trastuzumab approvals", "filters": {"cancer_types": ["breast", "lung"]}},
        dataset_version="version-2",
        settings=settings,
    )

    assert first == reordered
    assert first != changed_dataset


def test_ingestion_job_retries_and_uses_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    delays: list[float] = []
    monkeypatch.setattr("ingestion.jobs.notify_failure", lambda *_: pytest.fail("unexpected alert"))

    def runner(source_ids: Sequence[str]) -> int:
        calls.append(tuple(source_ids))
        return 1 if len(calls) == 1 else 0

    assert (
        run_ingestion_job(
            "test",
            ("ct18_rdna",),
            delay=delays.append,
            runner=runner,
        )
        == 0
    )
    assert calls == [("ct18_rdna",), ("ct18_rdna",)]
    assert delays == [30]


def test_ingestion_job_alerts_after_all_retries_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    import ingestion.jobs as jobs

    alerts: list[tuple[str, str]] = []
    attempts: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        jobs,
        "notify_alert",
        lambda message, *, event: alerts.append((message, event)),
    )

    def fail(sources: Sequence[str]) -> int:
        attempts.append(tuple(sources))
        return 1

    result = run_ingestion_job(
        "simulated-failure",
        ("ct18_rdna",),
        attempts=3,
        delay=lambda _: None,
        runner=fail,
    )

    assert result == 1
    assert len(attempts) == 3
    assert len(alerts) == 1
    assert alerts[0][1] == "ingestion_failure"
    assert "simulated-failure" in alerts[0][0]


def test_llm_outage_threshold_sends_operational_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import ingestion.scheduler as scheduler

    class RedisStub:
        def mget(self, *_keys: str) -> tuple[bytes, bytes]:
            return b"20", b"10"

        def set(self, *_args: object, **_kwargs: object) -> bool:
            return True

    alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(scheduler, "get_settings", lambda: SimpleNamespace(llm_enabled=True))
    monkeypatch.setattr(scheduler, "redis_client", lambda: RedisStub())
    monkeypatch.setattr(
        scheduler,
        "notify_alert",
        lambda message, *, event: alerts.append((message, event)),
    )

    scheduler.check_operational_alerts()

    assert len(alerts) == 1
    assert alerts[0][1] == "llm_fallback_rate"
    assert "50%" in alerts[0][0]


def test_stale_dataset_freshness_check_sends_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    import ingestion.scheduler as scheduler

    class SessionStub:
        def __init__(self, *, bind: object) -> None:
            pass

        def __enter__(self) -> SessionStub:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def scalar(self, *_args: object) -> datetime:
            return datetime.now(UTC) - timedelta(days=46)

    alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(scheduler, "Session", SessionStub)
    monkeypatch.setattr(scheduler, "get_engine", lambda: object())
    monkeypatch.setattr(scheduler, "redis_client", lambda: None)
    monkeypatch.setattr(
        scheduler,
        "notify_alert",
        lambda message, *, event: alerts.append((message, event)),
    )

    scheduler.check_data_freshness()

    assert len(alerts) == 1
    assert alerts[0][1] == "data_freshness"
    assert "46 days" in alerts[0][0]


def test_record_count_check_rejects_a_drop_over_ten_percent() -> None:
    assert record_count_is_safe(100, 90)
    assert not record_count_is_safe(100, 89)
    assert record_count_is_safe(0, 0)


def test_admin_endpoint_rejects_an_invalid_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("ADMIN_API_KEY", "correct-secret-value")
    get_settings.cache_clear()
    client = TestClient(create_app())
    response = client.get("/admin/ingest", headers={"X-API-Key": "incorrect"})
    assert response.status_code == 403
    assert "disclaimer" in response.json()
    get_settings.cache_clear()


def test_admin_ingestion_rejects_disabled_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("ADMIN_API_KEY", "correct-secret-value")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        response = client.post(
            "/admin/ingest",
            headers={"X-API-Key": "correct-secret-value"},
            json={"source_ids": ["nsq_alerts"]},
        )
    assert response.status_code == 422
    get_settings.cache_clear()


def test_scheduler_enables_monthly_and_only_configured_weekly_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    get_settings.cache_clear()

    jobs = {job.id for job in create_scheduler().get_jobs()}

    assert jobs == {"monthly-full", "operational-alerts", "data-freshness"}
    get_settings.cache_clear()


def test_security_headers_are_set_on_api_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    get_settings.cache_clear()
    monkeypatch.setattr(db, "check_db", lambda: True)
    with TestClient(create_app()) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Request-ID"]
    get_settings.cache_clear()


def test_rate_limited_responses_still_include_disclaimer_and_security_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.core.ops.rate_limit",
        lambda *_: (False, 0, 1_900_000_000),
    )
    with TestClient(create_app()) as client:
        response = client.get("/api/facets")
    assert response.status_code == 429
    assert "disclaimer" in response.json()
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Disclaimer"]
    get_settings.cache_clear()
