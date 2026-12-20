"""FastAPI application factory.

Run with:  uvicorn app.main:create_app --factory
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api.facets import router as facets_router
from app.api.health import router as health_router
from app.api.records import router as records_router
from app.api.search import router as search_router
from app.api.sources import router as sources_router
from app.core.config import get_settings
from app.guardrails.disclaimer import DisclaimerMiddleware, with_disclaimer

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
    # Added first so it sits inside CORS: every response, errors included, gets the
    # disclaimer (task P2.9).
    app.add_middleware(DisclaimerMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    for router in (health_router, search_router, records_router, facets_router, sources_router):
        app.include_router(router)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Log the details; never send a stack trace to the client.
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        # Starlette runs this handler outside the middleware stack, so the disclaimer
        # is added here directly (EC-P3C-12).
        return JSONResponse(
            status_code=500,
            content=with_disclaimer({"error": "internal_error"}),
            headers={"X-Disclaimer": with_disclaimer({})["disclaimer"]},
        )

    return app
