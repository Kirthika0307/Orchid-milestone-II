from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core import db
from app.core.config import get_settings
from app.core.ops import reset_redis_clients


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Read settings only from the real environment, never from a local .env file."""
    monkeypatch.setenv("APP_ENV_FILE", "")
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    reset_redis_clients()
    yield
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    reset_redis_clients()
