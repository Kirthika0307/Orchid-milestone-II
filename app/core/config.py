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

    # LLM (optional until Phase 3). Without a key, search still works but answers are off.
    anthropic_api_key: SecretStr | None = None
    llm_answer_model: str = "claude-sonnet-5-5"
    llm_fast_model: str = "claude-haiku-5-5"

    # Embeddings (Phase 3)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384

    # Storage and configuration
    raw_storage_path: Path = Path("data/raw")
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

    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def llm_enabled(self) -> bool:
        return self.anthropic_api_key is not None


def load_settings(env_file: str | None = ".env") -> Settings:
    """Load settings, raising ConfigError that names bad settings without their values."""
    try:
        # _env_file is a pydantic-settings init option that mypy does not see.
        return Settings(_env_file=env_file)  # type: ignore[call-arg]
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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running process.

    APP_ENV_FILE chooses the .env file to read; set it to an empty string to read
    only the real environment (the tests do this).
    """
    env_file = os.environ.get("APP_ENV_FILE", ".env") or None
    return load_settings(env_file)
