"""FastAPI application factory.

Run with:  uvicorn app.main:create_app --factory
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api.health import router as health_router
from app.core.config import get_settings

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    # Fails here, with a message naming the missing settings, if config is invalid (EC-P0-04).
    settings = get_settings()
    if not settings.llm_enabled:
        # EC-P0-05: the API still starts; LLM answers stay off until a key is set.
        logger.warning("ANTHROPIC_API_KEY is not set: LLM features are disabled.")

    app = FastAPI(
        title="CDSCO Oncology Approvals Assistant",
        version=__version__,
        description="Information only; consult a qualified oncologist. Not affiliated with CDSCO.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.include_router(health_router)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Log the details; never send a stack trace to the client.
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"error": "internal_error"})

    return app
