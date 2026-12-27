"""Shared ingestion job runner with bounded retries and failure notifications."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def notify_alert(message: str, *, event: str) -> None:
    settings = get_settings()
    if settings.ops_alert_webhook_url is None:
        logger.error(
            "Operational alert webhook is not configured",
            extra={"event": "alert_webhook_unconfigured", "alert_event": event},
        )
        return
    body = json.dumps({"text": message}).encode("utf-8")
    request = urllib.request.Request(
        settings.ops_alert_webhook_url.get_secret_value(),
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"alert webhook returned HTTP {response.status}")
    except (OSError, urllib.error.URLError, RuntimeError) as exc:
        logger.error(
            "Could not deliver ingestion failure alert (%s)",
            type(exc).__name__,
            extra={"event": "alert_delivery_failed", "alert_event": event},
        )


def notify_failure(job_name: str, error: str, attempts: int) -> None:
    notify_alert(
        f"OMII ingestion job '{job_name}' failed after {attempts} attempts "
        f"at {datetime.now(UTC).isoformat()} ({error}).",
        event="ingestion_failure",
    )


def run_ingestion_job(
    job_name: str,
    source_ids: Sequence[str] = (),
    *,
    attempts: int = 3,
    delay: Callable[[float], Any] = time.sleep,
    runner: Callable[[Sequence[str]], int] | None = None,
) -> int:
    """Run a pipeline job, retrying transient failures with exponential backoff."""
    if runner is None:
        from ingestion.pipeline import main

        def run_pipeline(sources: Sequence[str]) -> int:
            args = [argument for source in sources for argument in ("--source", source)]
            return main(args)

        runner = run_pipeline
    last_error = "pipeline returned a non-zero exit status"
    for attempt in range(1, attempts + 1):
        try:
            exit_code = runner(source_ids)
            if exit_code == 0:
                logger.info(
                    "Ingestion job completed",
                    extra={"event": "ingestion_job_completed", "job": job_name},
                )
                return 0
            last_error = f"pipeline exit code {exit_code}"
        except Exception as exc:
            last_error = type(exc).__name__
            logger.exception(
                "Ingestion job attempt failed",
                extra={"event": "ingestion_job_attempt_failed", "job": job_name},
            )
        if attempt < attempts:
            delay(min(30 * (2 ** (attempt - 1)), 300))
    logger.error(
        "Ingestion job exhausted retries",
        extra={"event": "ingestion_job_failed", "job": job_name, "attempts": attempts},
    )
    notify_failure(job_name, last_error, attempts)
    return 1
