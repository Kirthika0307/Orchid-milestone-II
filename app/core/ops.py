"""Operational controls: Redis-backed limits, cache, metrics, and request logs."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from logging import LogRecord
from typing import Any, cast

import anyio
from fastapi import Request
from redis import Redis
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from app.core.config import ConfigError, Settings, get_settings
from app.guardrails.disclaimer import with_disclaimer

logger = logging.getLogger(__name__)
API_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: "
    "https://fastapi.tiangolo.com; connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "frame-ancestors 'none'"
)
_local_lock = threading.Lock()
_local_windows: dict[str, tuple[int, float]] = {}


@lru_cache(maxsize=4)
def _redis_client_for_url(url: str | None) -> Redis | None:
    if url is None:
        return None
    return Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=0.25,
        socket_timeout=0.25,
    )


def redis_client(settings: Settings | None = None) -> Redis | None:
    settings = settings or get_settings()
    url = settings.redis_url.get_secret_value() if settings.redis_url else None
    return _redis_client_for_url(url)


def clear_redis_client() -> None:
    """Reset the cached client after changing settings in tests or worker processes."""
    client = redis_client()
    reset_redis_clients()
    if client is not None:
        client.close()


def reset_redis_clients() -> None:
    """Clear per-URL Redis client references without loading application settings."""
    _redis_client_for_url.cache_clear()


def _local_rate_limit(key: str, limit: int, now: float) -> tuple[bool, int, int]:
    with _local_lock:
        count, expires = _local_windows.get(key, (0, now + 60))
        if now >= expires:
            count, expires = 0, now + 60
        count += 1
        _local_windows[key] = (count, expires)
        if len(_local_windows) > 10_000:
            for old_key, (_, old_expiry) in list(_local_windows.items()):
                if old_expiry <= now:
                    del _local_windows[old_key]
        return count <= limit, max(0, limit - count), int(expires)


def rate_limit(ip: str, path: str, settings: Settings) -> tuple[bool, int, int]:
    """Enforce a one-minute per-IP window, shared through Redis when configured."""
    limit = (
        settings.search_rate_limit_per_minute
        if path == "/api/search"
        else settings.public_rate_limit_per_minute
    )
    now = time.time()
    window = int(now // 60)
    key = f"omii:rate:{ip}:{window}"
    client = redis_client(settings)
    if client is None:
        return _local_rate_limit(key, limit, now)
    try:
        pipe = client.pipeline()
        pipe.incr(key)
        pipe.expire(key, 61, nx=True)
        count, _ = pipe.execute()
        return int(count) <= limit, max(0, limit - int(count)), (window + 1) * 60
    except RedisError:
        if settings.app_env == "prod":
            raise
        logger.warning("Redis unavailable; using process-local rate limits")
        return _local_rate_limit(key, limit, now)


class RequestSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: Any, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        started = time.perf_counter()
        request_id = uuid.uuid4().hex
        response: Response
        remaining: int | None = None
        path = request.url.path
        if path.startswith("/api/") and path != "/api/health" and request.method != "OPTIONS":
            peer = request.client.host if request.client else "unknown"
            forwarded = request.headers.get("x-forwarded-for", "")
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            trusted = self.settings.trusted_proxy_count
            ip = hops[-trusted] if trusted and len(hops) >= trusted else peer
            try:
                allowed, remaining, reset = await anyio.to_thread.run_sync(
                    rate_limit, ip, path, self.settings
                )
            except RedisError:
                response = JSONResponse(
                    status_code=503,
                    content=with_disclaimer({"error": "rate_limit_unavailable"}),
                    headers={"X-Disclaimer": with_disclaimer({})["disclaimer"]},
                )
                response.headers["Retry-After"] = "60"
                self._secure(response, request_id)
                return response
            limit = (
                self.settings.search_rate_limit_per_minute
                if path == "/api/search"
                else self.settings.public_rate_limit_per_minute
            )
            if not allowed:
                response = JSONResponse(
                    status_code=429,
                    content=with_disclaimer({"error": "rate_limit_exceeded"}),
                    headers={"X-Disclaimer": with_disclaimer({})["disclaimer"]},
                )
                response.headers["Retry-After"] = str(max(1, reset - int(time.time())))
                response.headers["X-RateLimit-Limit"] = str(limit)
                response.headers["X-RateLimit-Remaining"] = "0"
                self._secure(response, request_id)
                return response
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Request failed", extra={"event": "request_failed", "path": path})
            raise
        response.headers["X-RateLimit-Limit"] = str(
            self.settings.search_rate_limit_per_minute
            if path == "/api/search"
            else self.settings.public_rate_limit_per_minute
        )
        if remaining is not None:
            response.headers["X-RateLimit-Remaining"] = str(remaining)
        self._secure(response, request_id)
        logger.info(
            "http_request",
            extra={
                "event": "http_request",
                "method": request.method,
                "path": path,
                "status_code": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "request_id": request_id,
            },
        )
        return response

    def _secure(self, response: Response, request_id: str) -> None:
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = API_CONTENT_SECURITY_POLICY
        if self.settings.app_env == "prod":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


class JsonLogFormatter(logging.Formatter):
    _FIELDS = (
        "event",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "request_id",
        "source_id",
        "document_id",
        "stage",
        "job",
        "attempts",
        "alert_event",
        "purpose",
        "model",
        "stop",
        "in",
        "out",
        "cache_read",
        "ms",
    )

    def format(self, record: LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in self._FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        return json.dumps(payload, ensure_ascii=True, default=str)


def configure_json_logging() -> None:
    root = logging.getLogger()
    for handler in root.handlers:
        if getattr(handler, "_omii_json", False):
            return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    handler._omii_json = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def cache_key(payload: dict[str, Any], *, dataset_version: str, settings: Settings) -> str:
    request = dict(payload)
    query = request.get("query")
    if isinstance(query, str):
        request["query"] = " ".join(query.split())
    filters = request.get("filters")
    if isinstance(filters, dict):
        request["filters"] = {
            name: sorted(value) if isinstance(value, list) else value
            for name, value in filters.items()
        }
    normalized = {
        "request": request,
        "dataset_version": dataset_version,
        "answer_model": settings.groq_answer_model,
        "parser_model": settings.groq_query_model,
        "embedding_model": settings.embedding_model,
        "llm_enabled": settings.llm_enabled,
    }
    digest = hashlib.sha256(
        json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"omii:search:{digest}"


def get_cached_search(key: str, settings: Settings) -> dict[str, Any] | None:
    client = redis_client(settings)
    if client is None:
        return None
    try:
        value = client.get(key)
        return json.loads(value) if value else None
    except (RedisError, json.JSONDecodeError):
        logger.warning("Search cache read failed", extra={"event": "search_cache_read_failed"})
        return None


def set_cached_search(key: str, value: dict[str, Any], ttl: int, settings: Settings) -> None:
    client = redis_client(settings)
    if client is None:
        return
    try:
        client.setex(key, ttl, json.dumps(value, separators=(",", ":"), default=str))
    except (RedisError, TypeError, ValueError):
        logger.warning("Search cache write failed", extra={"event": "search_cache_write_failed"})


def record_search_metrics(result: dict[str, Any], query: str, settings: Settings) -> None:
    client = redis_client(settings)
    if client is None:
        return
    today = datetime.now(UTC).date().isoformat()
    base = f"omii:metrics:{today}"
    pipeline = client.pipeline()
    pipeline.incr(f"{base}:searches")
    pipeline.expire(f"{base}:searches", 90 * 86400)
    answer = result.get("answer") or {}
    is_search = result.get("intent") != "out_of_scope"
    is_no_match = is_search and result.get("total", 0) == 0
    if is_no_match:
        pipeline.incr(f"{base}:no_matches")
        pipeline.expire(f"{base}:no_matches", 90 * 86400)
        digest = hashlib.sha256(query.strip().casefold().encode("utf-8")).hexdigest()[:16]
        key = f"omii:metrics:{today}:no_match_queries"
        pipeline.zincrby(key, 1, digest)
        pipeline.expire(key, 90 * 86400)
    if answer.get("generated_by") == "fallback":
        pipeline.incr(f"{base}:fallbacks")
        pipeline.expire(f"{base}:fallbacks", 90 * 86400)
    validation = answer.get("validation") or {}
    if validation.get("problems"):
        pipeline.incr(f"{base}:validator_failures")
        pipeline.expire(f"{base}:validator_failures", 90 * 86400)
    try:
        pipeline.execute()
    except RedisError:
        logger.warning("Search metric write failed", extra={"event": "search_metrics_write_failed"})


def record_llm_usage(model: str, input_tokens: int, output_tokens: int) -> None:
    try:
        client = redis_client()
    except ConfigError:
        logger.warning(
            "LLM usage metrics skipped because application settings are unavailable",
            extra={"event": "llm_metrics_settings_unavailable"},
        )
        return
    if client is None:
        return
    today = datetime.now(UTC).date().isoformat()
    key = f"omii:metrics:{today}:tokens:{hashlib.sha256(model.encode()).hexdigest()[:12]}"
    try:
        pipe = client.pipeline()
        pipe.hincrby(key, "input", input_tokens)
        pipe.hincrby(key, "output", output_tokens)
        pipe.hset(key, "model", model)
        pipe.expire(key, 90 * 86400)
        pipe.execute()
    except RedisError:
        logger.warning("LLM token metric write failed", extra={"event": "llm_metrics_write_failed"})


def operational_metrics() -> dict[str, Any]:
    client = redis_client()
    if client is None:
        return {"available": False, "days": 30}
    since = datetime.now(UTC).date() - timedelta(days=29)
    searches = no_matches = fallbacks = validator_failures = input_tokens = output_tokens = 0
    top_queries: dict[str, float] = {}
    try:
        for offset in range(30):
            day = (since + timedelta(days=offset)).isoformat()
            base = f"omii:metrics:{day}"
            values: list[bytes | str | None] = client.mget(
                [
                    f"{base}:searches",
                    f"{base}:no_matches",
                    f"{base}:fallbacks",
                    f"{base}:validator_failures",
                ]
            )
            searches += int(values[0] or "0")
            no_matches += int(values[1] or "0")
            fallbacks += int(values[2] or "0")
            validator_failures += int(values[3] or "0")
            ranked = cast(
                list[tuple[str, float]],
                client.zrevrange(f"{base}:no_match_queries", 0, 9, withscores=True),
            )
            for digest, count in ranked:
                top_queries[digest] = top_queries.get(digest, 0) + float(count)
            for key in client.scan_iter(match=f"{base}:tokens:*"):
                usage = client.hgetall(key)
                input_tokens += int(usage.get("input", 0))
                output_tokens += int(usage.get("output", 0))
    except RedisError:
        logger.warning("Operational metrics read failed", extra={"event": "metrics_read_failed"})
        return {"available": False, "days": 30}
    settings = get_settings()
    estimated_cost = None
    if (
        settings.llm_input_usd_per_million_tokens is not None
        and settings.llm_output_usd_per_million_tokens is not None
    ):
        estimated_cost = (
            input_tokens * settings.llm_input_usd_per_million_tokens
            + output_tokens * settings.llm_output_usd_per_million_tokens
        ) / 1_000_000
    return {
        "available": True,
        "days": 30,
        "searches": searches,
        "no_matches": no_matches,
        "no_match_rate": no_matches / searches if searches else 0.0,
        "fallbacks": fallbacks,
        "validator_failures": validator_failures,
        "top_no_match_query_hashes": [
            {"sha256_prefix": digest, "count": count}
            for digest, count in sorted(
                top_queries.items(), key=lambda item: item[1], reverse=True
            )[:10]
        ],
        "llm_input_tokens": input_tokens,
        "llm_output_tokens": output_tokens,
        "estimated_llm_cost_usd": round(estimated_cost, 4) if estimated_cost is not None else None,
    }
