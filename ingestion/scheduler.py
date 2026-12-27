"""Monthly full ingestion and weekly NSQ refresh scheduler (task P6.1)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.models import DatasetVersion
from app.core.ops import redis_client
from ingestion.jobs import notify_alert, run_ingestion_job
from ingestion.sources import load_sources

logger = logging.getLogger(__name__)


def create_scheduler() -> BlockingScheduler:
    settings = get_settings()
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        run_ingestion_job,
        CronTrigger(day=1, hour=2, minute=0, timezone="UTC"),
        args=["monthly-full"],
        id="monthly-full",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=6 * 3600,
    )
    scheduler.add_job(
        check_operational_alerts,
        CronTrigger(minute=5, timezone="UTC"),
        id="operational-alerts",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        check_data_freshness,
        CronTrigger(hour=3, minute=15, timezone="UTC"),
        id="data-freshness",
        max_instances=1,
        coalesce=True,
    )
    enabled_nsq = any(
        source.enabled and source.source_id == "nsq_alerts"
        for source in load_sources(settings.config_dir)
    )
    if enabled_nsq:
        scheduler.add_job(
            run_ingestion_job,
            CronTrigger(day_of_week="mon", hour=4, minute=0, timezone="UTC"),
            args=["weekly-nsq", ["nsq_alerts"]],
            id="weekly-nsq",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=6 * 3600,
        )
    else:
        logger.warning(
            "Weekly NSQ ingestion is not scheduled because nsq_alerts is disabled",
            extra={"event": "weekly_nsq_schedule_disabled"},
        )
    return scheduler


def _notify_once(key: str, message: str, event: str) -> None:
    client = redis_client()
    if client is None:
        notify_alert(message, event=event)
        return
    try:
        if client.set(key, "sent", nx=True, ex=86400):
            notify_alert(message, event=event)
    except RedisError:
        logger.exception(
            "Could not deduplicate operational alert",
            extra={"event": "alert_deduplication_failed", "alert_event": event},
        )
        notify_alert(message, event=event)


def check_operational_alerts() -> None:
    settings = get_settings()
    if not settings.llm_enabled:
        return
    client = redis_client()
    if client is None:
        return
    today = datetime.now(UTC).date().isoformat()
    try:
        searches, fallbacks = client.mget(
            f"omii:metrics:{today}:searches", f"omii:metrics:{today}:fallbacks"
        )
    except RedisError:
        logger.exception("Could not read operational alert counters")
        return
    total, failed = int(searches or 0), int(fallbacks or 0)
    if total >= 20 and failed / total >= 0.5:
        hour = datetime.now(UTC).strftime("%Y%m%d%H")
        _notify_once(
            f"omii:alerts:llm-fallback:{hour}",
            f"OMII LLM fallback rate is {failed / total:.0%} across {total} searches today.",
            "llm_fallback_rate",
        )


def check_data_freshness() -> None:
    try:
        with Session(bind=get_engine()) as session:
            latest = session.scalar(
                select(func.max(DatasetVersion.published_at)).where(
                    DatasetVersion.status == "published"
                )
            )
    except SQLAlchemyError:
        logger.exception("Could not check dataset freshness")
        return
    now = datetime.now(UTC)
    if latest is None:
        age = "no successful publish has been recorded"
    else:
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=UTC)
        if now - latest <= timedelta(days=45):
            return
        age = f"last publish was {(now - latest).days} days ago"
    today = now.date().isoformat()
    _notify_once(
        f"omii:alerts:data-freshness:{today}",
        f"OMII data-freshness alert: {age}.",
        "data_freshness",
    )


def main() -> None:
    scheduler = create_scheduler()
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown(wait=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
