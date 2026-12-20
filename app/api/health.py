"""GET /api/health (task P0.8)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response, status

from app import __version__
from app.core import db
from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/api/health")
def health(response: Response) -> dict[str, Any]:
    """Liveness and database status. Returns 503 when the database is down (EC-P0-06)."""
    db_ok = db.check_db()
    if not db_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ok" if db_ok else "degraded",
        "db": "ok" if db_ok else "down",
        "llm": "configured" if get_settings().llm_enabled else "not_configured",
        "version": __version__,
    }
