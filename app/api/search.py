"""POST /api/search (task P2.5). No LLM in Phase 2: `answer` is always null."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.search import service
from app.search.filters import SearchRequest

router = APIRouter(tags=["search"])


@router.post("/api/search")
def search(
    request: SearchRequest,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    return service.search(session, request, settings)
