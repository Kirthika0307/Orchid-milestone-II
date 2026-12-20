from __future__ import annotations

import pytest

from app.core.config import ConfigError, load_settings

VALID_URL = "postgresql+psycopg://user:pw@localhost:5432/db"


def test_missing_database_url_names_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        load_settings(env_file=None)


def test_config_error_does_not_leak_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    # EC-P0-04: the error names settings but never prints values.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-SECRET-VALUE-123")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(env_file=None)
    assert "SECRET-VALUE-123" not in str(excinfo.value)
    # The original pydantic error (which can contain values) is not chained.
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__


def test_invalid_database_url_does_not_leak_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "mysql://user:hunter2@localhost/db")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(env_file=None)
    assert "DATABASE_URL" in str(excinfo.value)
    assert "hunter2" not in str(excinfo.value)


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_database_url_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DATABASE_URL", value)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        load_settings(env_file=None)


@pytest.mark.parametrize(
    "given",
    [
        "postgresql://user:pw@localhost:5432/db",
        "postgres://user:pw@localhost:5432/db",
        VALID_URL,
    ],
)
def test_database_url_uses_psycopg_driver(monkeypatch: pytest.MonkeyPatch, given: str) -> None:
    monkeypatch.setenv("DATABASE_URL", given)
    settings = load_settings(env_file=None)
    assert settings.database_url.get_secret_value() == VALID_URL


def test_settings_repr_hides_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-SECRET-VALUE-123")
    text = repr(load_settings(env_file=None))
    assert "SECRET-VALUE-123" not in text
    assert ":pw@" not in text


@pytest.mark.parametrize("key", [None, "", "   "])
def test_llm_disabled_without_key(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    # EC-P0-05: a missing or empty key turns LLM features off; it is not an error.
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    if key is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    settings = load_settings(env_file=None)
    assert settings.anthropic_api_key is None
    assert not settings.llm_enabled


def test_llm_enabled_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-123")
    assert load_settings(env_file=None).llm_enabled


def test_defaults_match_architecture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    settings = load_settings(env_file=None)
    assert settings.llm_answer_model == "claude-sonnet-5-5"
    assert settings.llm_fast_model == "claude-haiku-5-5"
    assert settings.embedding_dim == 384
    assert settings.crawler_rate_limit_per_sec <= 1.0
    assert settings.prompt_max_records == 20


def test_crawler_rate_limit_cannot_exceed_one_per_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("CRAWLER_RATE_LIMIT_PER_SEC", "5")
    with pytest.raises(ConfigError, match="CRAWLER_RATE_LIMIT_PER_SEC"):
        load_settings(env_file=None)
