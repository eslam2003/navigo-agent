"""Audit log (security part 6): who did what, when. No secrets, no message text, ids only.

Events: access_denied, access_approved, access_revoked, admin_denied, rate_limited,
input_rejected, request_refused, login_ok, login_failed, booking_done, payment_confirmed,
payment_declined, data_deleted, rawdah_reminder_set, rawdah_reminder_cancelled,
rawdah_reminder_delivered, rawdah_personal_data_refused.

Each event is a JSON line on the `navigo.audit` logger (covered by the redaction filter) and,
when a sink is configured, also appended to a capped Redis list (`navigo:audit`, newest last) and
to an outbox list (`navigo:audit:outbox`) that `app.db.audit_sink` drains into the Postgres table
`audit_log` (Phase 7). Writing stays a fast Redis push, so auditing never blocks a request.
"""

import json
import logging
import time

log = logging.getLogger("navigo.audit")
AUDIT_KEY = "navigo:audit"
AUDIT_MAX = 10_000
OUTBOX_KEY = "navigo:audit:outbox"
OUTBOX_MAX = 100_000  # if Postgres is down for long, the oldest entries are dropped
_ALLOWED = (str, int, float, bool, type(None))

_sink = None


def configure(redis_client) -> None:
    global _sink
    _sink = redis_client


def audit(event: str, *, user: int | None = None, **fields) -> dict:
    # only plain scalars; anything else is dropped so objects/text can't slip in by accident
    entry = {"ts": round(time.time(), 3), "event": event, "user": user}
    entry |= {k: v for k, v in fields.items() if isinstance(v, _ALLOWED)}
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    level = logging.WARNING if event.endswith(("denied", "revoked", "failed")) else logging.INFO
    log.log(level, "%s", line)
    if _sink is not None:
        try:
            pipe = _sink.pipeline()
            pipe.rpush(AUDIT_KEY, line)
            pipe.ltrim(AUDIT_KEY, -AUDIT_MAX, -1)
            pipe.rpush(OUTBOX_KEY, line)
            pipe.ltrim(OUTBOX_KEY, -OUTBOX_MAX, -1)
            pipe.execute()
        except Exception:  # auditing must never break the request
            logging.getLogger(__name__).exception("audit sink failed")
    return entry


def recent(n: int = 50) -> list[dict]:
    if _sink is None:
        return []
    return [json.loads(x) for x in _sink.lrange(AUDIT_KEY, -n, -1)]
