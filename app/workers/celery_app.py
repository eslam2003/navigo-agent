"""Celery app + beat schedule.

Windows (local):
  uv run celery -A app.workers.celery_app worker --pool=solo --loglevel=info
  uv run celery -A app.workers.celery_app beat --loglevel=info
"""

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger

from app.core.config import get_settings
from app.core.logging import RedactingFilter
from app.core.startup import enforce_startup

settings = get_settings()
# Worker AND beat import this module: refuse APP_ENV=production with leaked secrets.
enforce_startup("celery")

celery_app = Celery(
    "navigo", broker=settings.redis_url.get_secret_value(), include=["app.workers.tasks"]
)

# Scan often enough to honour short local intervals; each request still respects its own
# next_check_at (>= MONITOR_MIN_INTERVAL_SECONDS + jitter).
SCAN_EVERY_SECONDS = max(5.0, min(30.0, settings.monitor_interval_seconds / 6))
REMINDER_SCAN_SECONDS = settings.reminder_scan_seconds


@after_setup_logger.connect
@after_setup_task_logger.connect
def _redact_celery_logs(logger=None, **_):
    # Celery replaces the root handlers: put the redaction filter on its handlers too.
    for handler in logger.handlers if logger else []:
        handler.addFilter(RedactingFilter())


celery_app.conf.update(
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    task_acks_late=False,
    timezone="UTC",
    beat_schedule={
        "monitor-scan": {
            "task": "app.workers.tasks.scan_monitoring",
            "schedule": SCAN_EVERY_SECONDS,
            # a missed scan is simply skipped; the next one picks up due requests
            "options": {"expires": SCAN_EVERY_SECONDS},
        },
        "reminder-scan": {
            "task": "app.workers.tasks.scan_reminders",
            "schedule": REMINDER_SCAN_SECONDS,
            "options": {"expires": REMINDER_SCAN_SECONDS},
        },
    },
)
