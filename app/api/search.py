"""POST /api/search (tasks P2.5, P3.5-P3.9)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.dataset import current_dataset
from app.core.db import get_session
from app.core.ops import cache_key, get_cached_search, record_search_metrics, set_cached_search
from app.llm.client import LLMClient, make_client
from app.search import service
from app.search.filters import SearchRequest

router = APIRouter(tags=["search"])


@lru_cache(maxsize=2)
def _client_for(api_key: str | None) -> LLMClient | None:
    return make_client(api_key)


def get_llm(settings: Annotated[Settings, Depends(get_settings)]) -> LLMClient | None:
    """The LLM client, or None when no key is configured (search still works)."""
    key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
    return _client_for(key)


@router.post("/api/search")
def search(
    request: SearchRequest,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    llm: Annotated[LLMClient | None, Depends(get_llm)],
) -> dict[str, Any]:
    dataset = current_dataset(session)
    key = (
        cache_key(
            request.model_dump(mode="json"),
            dataset_version=dataset.dataset_version,
            settings=settings,
        )
        if dataset.dataset_version
        else None
    )
    result = get_cached_search(key, settings) if key else None
    if result is None:
        result = service.search(session, request, settings, llm)
        if key:
            set_cached_search(key, result, settings.search_cache_ttl_seconds, settings)
    record_search_metrics(result, request.query, settings)
    return result
