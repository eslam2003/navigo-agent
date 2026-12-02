"""Celery tasks."""

import asyncio
import contextlib
import logging
from functools import lru_cache

import redis

from app.adapters.registry import default_factory
from app.adapters.session_store import SessionStore
from app.agent.reminders import RedisReminderStore
from app.agent.requests import RedisRequestStore
from app.core import audit as audit_log
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.workers.celery_app import celery_app
from app.workers.events import RedisEventQueue
from app.workers.monitor import MonitorService
from app.workers.reminders import ReminderService

log = logging.getLogger(__name__)
SCAN_LOCK = "navigo:lock:monitor-scan"
REMINDER_SCAN_LOCK = "navigo:lock:reminder-scan"


@lru_cache
def redis_client() -> redis.Redis:
    r = redis.Redis.from_url(get_settings().redis_url.get_secret_value(), decode_responses=True)
    audit_log.configure(r)
    return r


def build_reminders() -> ReminderService:
    r = redis_client()
    return ReminderService(RedisReminderStore(r), RedisEventQueue(r))


def build_monitor() -> MonitorService:
    s = get_settings()
    r = redis_client()
    return MonitorService(
        RedisRequestStore(r),
        RedisEventQueue(r),
        default_factory,
        SessionStore(),
        interval=s.monitor_interval_seconds,
        jitter_ratio=s.monitor_jitter_ratio,
        max_backoff=s.monitor_max_backoff_seconds,
        max_checks=s.monitor_max_checks_per_scan,
    )


@celery_app.task(name="app.workers.tasks.scan_monitoring")
def scan_monitoring() -> dict:
    setup_logging()
    # Never run two scans at once (e.g. a slow scan overlapping the next beat tick).
    lock = redis_client().lock(SCAN_LOCK, timeout=600, blocking=False)
    if not lock.acquire(blocking=False):
        return {"skipped": True}
    try:
        counts = asyncio.run(build_monitor().run_due())
        if counts["checked"]:
            log.info("monitor scan: %s", counts)
        return counts
    finally:
        with contextlib.suppress(redis.exceptions.LockError):
            lock.release()


@celery_app.task(name="app.workers.tasks.scan_reminders")
def scan_reminders() -> dict:
    setup_logging()
    lock = redis_client().lock(REMINDER_SCAN_LOCK, timeout=120, blocking=False)
    if not lock.acquire(blocking=False):
        return {"skipped": True}
    try:
        counts = build_reminders().run_due()  # no site/browser work: synchronous
        if counts["fired"]:
            log.info("reminder scan: %s", counts)
        return counts
    finally:
        with contextlib.suppress(redis.exceptions.LockError):
            lock.release()
