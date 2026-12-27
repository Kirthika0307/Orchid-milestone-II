"""Application settings (task P0.7).

Settings come from environment variables, or from a `.env` file in the working
directory. See `.env.example` for every setting.

Error messages name the settings that are missing or invalid, but never print
their values, so secrets cannot leak into logs (edge case EC-P0-04).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    """Raised when settings are missing or invalid. The message never contains values."""


_POSTGRES_PREFIXES = ("postgresql+psycopg://", "postgresql://", "postgres://")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"

    # Database (required)
    database_url: SecretStr

    # Groq LLM (optional). Without a key, structured search still works without AI answers.
    groq_api_key: SecretStr | None = None
    groq_query_model: Literal["openai/gpt-oss-120b", "qwen/qwen3.6-27b"] = "openai/gpt-oss-120b"
    groq_answer_model: Literal["openai/gpt-oss-120b", "qwen/qwen3.6-27b"] = "openai/gpt-oss-120b"

    # LLM call limits (Phase 3). Search never waits long on the parser: on a timeout it
    # falls back to keyword search (EC-P3A-01).
    llm_parser_timeout_s: float = Field(default=4.0, gt=0)
    llm_answer_timeout_s: float = Field(default=45.0, gt=0)
    llm_answer_max_tokens: int = Field(default=8000, ge=1000)
    llm_answer_effort: Literal["low", "medium", "high"] = "low"
    # Refusals on the answer model are retried on another model by the API (server-side
    # fallback). Turn off for platforms that do not offer it.
    llm_server_fallback: bool = False

    # Embeddings (Phase 3). "hashing" is a dependency-free stand-in for tests and offline
    # development only: it matches shared words, not meaning. "none" turns vectors off.
    embedding_backend: Literal["sentence_transformers", "hashing", "none"] = "sentence_transformers"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    # Cosine similarity below this does not count as a match (EC-P3A-11). bge models give
    # unrelated texts fairly high scores, so tune this on the query gold set.
    vector_min_similarity: float = Field(default=0.75, ge=0, le=1)

    # Storage and configuration
    raw_storage_path: Path = Path("data/raw")
    raw_storage_s3_bucket: str | None = None
    config_dir: Path = Path("config")

    # Crawler (Phase 1). The user agent is generic and carries no personal details.
    crawler_user_agent: str = "cdsco-onco-assistant/0.1 (public-data research)"
    crawler_rate_limit_per_sec: float = Field(default=1.0, gt=0, le=1.0)

    # Thresholds (architecture.md §5 and §7)
    ingredient_fuzzy_min: int = Field(default=92, ge=0, le=100)
    nsq_match_min: int = Field(default=90, ge=0, le=100)
    llm_tag_min_confidence: float = Field(default=0.7, ge=0, le=1)
    prompt_max_records: int = Field(default=20, ge=1)
    ui_max_results: int = Field(default=50, ge=1)

    # API
    cors_origins: list[str] = ["http://localhost:3000"]
    redis_url: SecretStr | None = None
    admin_api_key: SecretStr | None = None
    ops_alert_webhook_url: SecretStr | None = None
    public_rate_limit_per_minute: int = Field(default=120, ge=1)
    search_rate_limit_per_minute: int = Field(default=30, ge=1)
    trusted_proxy_count: int = Field(default=0, ge=0, le=10)
    search_cache_ttl_seconds: int = Field(default=300, ge=1, le=3600)
    llm_input_usd_per_million_tokens: float | None = Field(default=None, ge=0)
    llm_output_usd_per_million_tokens: float | None = Field(default=None, ge=0)

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: SecretStr) -> SecretStr:
        url = value.get_secret_value().strip()
        if not url:
            raise ValueError("must not be empty")
        if not url.startswith(_POSTGRES_PREFIXES):
            raise ValueError("must be a PostgreSQL URL")
        # Use the psycopg 3 driver whatever form of PostgreSQL URL was given.
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                url = "postgresql+psycopg://" + url[len(prefix) :]
        return SecretStr(url)

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("redis_url", "admin_api_key", "ops_alert_webhook_url", mode="before")
    @classmethod
    def _empty_operations_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def llm_enabled(self) -> bool:
        return self.groq_api_key is not None


def load_settings(env_file: str | None = ".env") -> Settings:
    """Load settings, raising ConfigError that names bad settings without their values."""
    try:
        # _env_file is a pydantic-settings init option that mypy does not see.
        settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    except ValidationError as exc:
        names = sorted(
            {str(err["loc"][0]).upper() if err["loc"] else "<settings>" for err in exc.errors()}
        )
        # `from None` drops the original error, whose text can include setting values.
        raise ConfigError(
            "Missing or invalid settings: "
            + ", ".join(names)
            + ". Set them in the environment or in .env (see .env.example)."
        ) from None
    if settings.app_env == "prod":
        problems = []
        if settings.redis_url is None:
            problems.append("REDIS_URL")
        if settings.ops_alert_webhook_url is None:
            problems.append("OPS_ALERT_WEBHOOK_URL")
        elif not settings.ops_alert_webhook_url.get_secret_value().startswith("https://"):
            problems.append("OPS_ALERT_WEBHOOK_URL (must use HTTPS)")
        if settings.admin_api_key is None or len(settings.admin_api_key.get_secret_value()) < 32:
            problems.append("ADMIN_API_KEY (at least 32 characters)")
        if "*" in settings.cors_origins:
            problems.append("CORS_ORIGINS (wildcards are not allowed in production)")
        if any(not origin.startswith("https://") for origin in settings.cors_origins):
            problems.append("CORS_ORIGINS (production origins must use HTTPS)")
        if settings.trusted_proxy_count < 1:
            problems.append("TRUSTED_PROXY_COUNT (configure the reverse-proxy chain)")
        if problems:
            raise ConfigError(
                "Missing or invalid settings for APP_ENV=prod: "
                + ", ".join(problems)
                + ". Set them in the environment or in .env (see .env.example)."
            )
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running process.

    APP_ENV_FILE chooses the .env file to read; set it to an empty string to read
    only the real environment (the tests do this).
    """
    env_file = os.environ.get("APP_ENV_FILE", ".env") or None
    return load_settings(env_file)
