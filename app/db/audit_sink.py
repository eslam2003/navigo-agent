"""Moves audit entries from the Redis outbox into Postgres `audit_log` (Phase 7).

At-least-once: a batch is read, inserted, and only then trimmed from the outbox. A crash between
the insert and the trim can duplicate a batch; that is acceptable for an audit trail, losing
entries is not. Rows older than AUDIT_RETENTION_DAYS are deleted once an hour.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.audit import OUTBOX_KEY
from app.db.models import audit_log

log = logging.getLogger(__name__)
BATCH = 500


def _row(line: str) -> dict | None:
    try:
        e = json.loads(line)
        ts = datetime.fromtimestamp(float(e.pop("ts")), UTC)
        event = str(e.pop("event"))[:64]
        user = e.pop("user", None)
        return {"ts": ts, "event": event, "user_id": user, "fields": e}
    except (ValueError, KeyError, TypeError):
        return None  # malformed: never let one bad line block the outbox


async def drain_once(redis, engine: AsyncEngine) -> int:
    """Move up to BATCH outbox entries; returns how many were taken off the outbox.
    `redis` is an asyncio client with decode_responses=True."""
    lines = await redis.lrange(OUTBOX_KEY, 0, BATCH - 1)
    if not lines:
        return 0
    rows = [r for r in map(_row, lines) if r is not None]
    if rows:
        async with engine.begin() as c:
            await c.execute(insert(audit_log), rows)
    await redis.ltrim(OUTBOX_KEY, len(lines), -1)
    return len(lines)


async def purge_old(engine: AsyncEngine, retention_days: int) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    async with engine.begin() as c:
        res = await c.execute(delete(audit_log).where(audit_log.c.ts < cutoff))
    return res.rowcount


async def run_audit_sink(
    redis, engine: AsyncEngine, retention_days: int, interval: float = 5.0
) -> None:
    last_purge = 0.0
    loop = asyncio.get_running_loop()
    while True:
        try:
            while await drain_once(redis, engine) >= BATCH:
                pass
            if loop.time() - last_purge > 3600:
                await purge_old(engine, retention_days)
                last_purge = loop.time()
        except asyncio.CancelledError:
            raise
        except Exception:  # Postgres down: entries wait in the outbox, retry later
            log.warning("audit sink: Postgres write failed, will retry", exc_info=True)
        await asyncio.sleep(interval)
