"""Booking requests (shared by the bot and the monitoring worker) and the booking ledger.

- RequestStore: in-memory (tests / single process).
- RedisRequestStore: shared between the bot process and Celery workers.
Both store requests as JSON, so they behave identically (no shared mutable objects): callers
must persist changes with `update()` / `update_if()`. Requests stay in Redis (encrypted, shared
with the worker); the durable booking record is the Postgres ledger (app.db.ledger, Phase 7).
"""

import json
import secrets
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Protocol

from app.agent.intent import BookingIntent

ACTIVE_STATUSES = {
    "searching",
    "awaiting_login",
    "awaiting_confirmation",
    "awaiting_payment",
    "monitoring_pending",
    "monitoring",
}
MONITORING_STATUSES = {"monitoring_pending", "monitoring"}
# superseded: monitoring stopped because the user booked the same service via another request
TERMINAL_STATUSES = {"booked", "cancelled", "failed", "no_slots", "superseded"}


@dataclass
class BookingRequest:
    id: str
    user_id: int
    intent: BookingIntent
    status: str = "searching"
    created_at: datetime = field(default_factory=datetime.now)
    booking_ref: str | None = None
    booked_at: float | None = None  # epoch seconds
    booked_slot: str | None = None  # ISO start of the booked slot
    # where/how to talk to the user (the worker notifies through the bot)
    chat_id: int | None = None
    lang: str = "ar"
    full_name: str = ""
    # graph run counter: every (re)start of the flow uses a fresh LangGraph thread
    run: int = 0
    # monitoring
    next_check_at: float | None = None
    last_checked_at: float | None = None
    failures: int = 0

    @property
    def task_id(self) -> str:
        return f"{self.id}-{self.run}"

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def to_json(self) -> str:
        d = asdict(self)
        d["intent"] = self.intent.model_dump(mode="json")
        d["created_at"] = self.created_at.isoformat()
        return json.dumps(d)

    @classmethod
    def from_json(cls, raw: str | bytes) -> "BookingRequest":
        d = json.loads(raw)
        d["intent"] = BookingIntent.model_validate(d["intent"])
        d["created_at"] = datetime.fromisoformat(d["created_at"])
        # tolerate fields written by a newer process (bot/worker restarted at different times)
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


def request_key(user_id: int, i: BookingIntent) -> tuple:
    """Two requests with the same key are the same request (finalization is idempotent)."""
    return (user_id, i.site, i.service, i.earliest, i.latest, i.date_flexible, i.time_of_day)


class RequestStore:
    """In-memory implementation. Subclasses override the storage primitives only."""

    def __init__(self):
        self._data: dict[str, str] = {}
        self._mutex = threading.RLock()

    # ---------------------------------------------------------------- primitives

    def _read(self, request_id: str) -> str | None:
        return self._data.get(request_id)

    def _write(self, req: BookingRequest) -> None:
        self._data[req.id] = req.to_json()

    def _all_raw(self) -> list[str]:
        return list(self._data.values())

    def _user_lock(self, user_id: int):
        return self._mutex

    def _request_lock(self, request_id: str):
        return self._mutex

    # ---------------------------------------------------------------- API

    def get(self, request_id: str) -> BookingRequest | None:
        raw = self._read(request_id)
        return BookingRequest.from_json(raw) if raw else None

    def all(self) -> list[BookingRequest]:
        return [BookingRequest.from_json(r) for r in self._all_raw()]

    def create_or_get(
        self,
        user_id: int,
        intent: BookingIntent,
        *,
        chat_id: int | None = None,
        lang: str = "ar",
        full_name: str = "",
    ) -> tuple[BookingRequest, bool]:
        with self._user_lock(user_id):
            existing = self.find_active(user_id, intent)
            if existing is not None:
                if intent.monitor_if_none and not existing.intent.monitor_if_none:
                    intent2 = existing.intent.model_copy(update={"monitor_if_none": True})
                    existing = self.update(existing.id, intent=intent2) or existing
                return existing, False
            req = BookingRequest(
                id=secrets.token_hex(4),
                user_id=user_id,
                intent=intent.model_copy(),
                chat_id=chat_id,
                lang=lang,
                full_name=full_name,
            )
            self._write(req)
            return req, True

    def find_active(self, user_id: int, intent: BookingIntent) -> BookingRequest | None:
        key = request_key(user_id, intent)
        return next(
            (
                r
                for r in self.all()
                if r.user_id == user_id and r.active and request_key(r.user_id, r.intent) == key
            ),
            None,
        )

    def update(self, request_id: str, **fields) -> BookingRequest | None:
        return self.update_if(request_id, None, **fields)

    def update_if(
        self, request_id: str, allowed_statuses: set[str] | None, **fields
    ) -> BookingRequest | None:
        """Apply `fields` only if the current status is in `allowed_statuses` (None = any).
        Returns the updated request, or None if missing / status changed meanwhile."""
        with self._request_lock(request_id):
            req = self.get(request_id)
            if req is None or (allowed_statuses is not None and req.status not in allowed_statuses):
                return None
            for k, v in fields.items():
                setattr(req, k, v)
            self._write(req)
            return req

    def active(self, user_id: int) -> list[BookingRequest]:
        return sorted(
            (r for r in self.all() if r.user_id == user_id and r.active),
            key=lambda r: r.created_at,
        )

    def delete_user(self, user_id: int) -> int:
        with self._mutex:
            mine = [r.id for r in self.all() if r.user_id == user_id]
            for i in mine:
                self._data.pop(i, None)
        return len(mine)

    def with_status(self, *statuses: str) -> list[BookingRequest]:
        return [r for r in self.all() if r.status in statuses]

    def recent_booked(self, user_id: int, since: float, limit: int = 3) -> list[BookingRequest]:
        """The user's bookings made at/after `since` (epoch seconds), newest first."""
        booked = [
            r
            for r in self.all()
            if r.user_id == user_id and r.status == "booked" and (r.booked_at or 0) >= since
        ]
        booked.sort(key=lambda r: r.booked_at or 0, reverse=True)
        return booked[:limit]

    def supersede_monitoring(self, booked: BookingRequest) -> list[BookingRequest]:
        """Stop the user's other monitored requests for the service that was just booked."""
        out = []
        for r in self.with_status(*MONITORING_STATUSES):
            if (
                r.id != booked.id
                and r.user_id == booked.user_id
                and r.intent.site == booked.intent.site
                and r.intent.service == booked.intent.service
            ):
                # update_if: the worker may be moving it to "searching" right now
                done = self.update_if(r.id, MONITORING_STATUSES, status="superseded")
                if done is not None:
                    out.append(done)
        return out


class RedisRequestStore(RequestStore):
    """Shared store for the bot and Celery workers (sync redis client; local Redis is fast).

    Values are Fernet-encrypted (key ring, app.core.crypto): requests hold personal data
    (full name, chat id, booking reference) and Redis snapshots to disk. Finished requests
    expire after FINISHED_REQUEST_TTL_DAYS; active ones never expire. Legacy plaintext values are
    still readable and are encrypted on their next write (or by scripts/archive/encrypt_redis.py).
    """

    def __init__(self, redis_client, prefix: str = "navigo:", finished_ttl: int | None = None):
        super().__init__()
        self.r = redis_client
        self.prefix = prefix
        if finished_ttl is None:
            from app.core.config import get_settings

            finished_ttl = get_settings().finished_request_ttl_days * 86400
        self.finished_ttl = finished_ttl

    def _key(self, request_id: str) -> str:
        return f"{self.prefix}req:{request_id}"

    @staticmethod
    def _open(raw: str | bytes | None) -> str | None:
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode()
        if raw.startswith("{"):  # legacy plaintext (before encryption at rest)
            return raw
        from app.core.crypto import fernet

        return fernet().decrypt(raw.encode()).decode()

    @staticmethod
    def _seal(req: BookingRequest) -> str:
        from app.core.crypto import fernet

        return fernet().encrypt(req.to_json().encode()).decode()

    def _read(self, request_id: str) -> str | None:
        return self._open(self.r.get(self._key(request_id)))

    def _write(self, req: BookingRequest) -> None:
        pipe = self.r.pipeline()
        pipe.set(self._key(req.id), self._seal(req), ex=None if req.active else self.finished_ttl)
        pipe.sadd(f"{self.prefix}reqs", req.id)
        pipe.execute()

    def _all_raw(self) -> list[str]:
        ids = sorted(self.r.smembers(f"{self.prefix}reqs"))
        if not ids:
            return []
        values = self.r.mget([self._key(i) for i in ids])
        expired = [i for i, v in zip(ids, values, strict=True) if v is None]
        if expired:  # TTL removed the value: drop it from the index too
            self.r.srem(f"{self.prefix}reqs", *expired)
        return [self._open(v) for v in values if v is not None]

    def delete_user(self, user_id: int) -> int:
        mine = [r.id for r in self.all() if r.user_id == user_id]
        if mine:
            pipe = self.r.pipeline()
            pipe.delete(*[self._key(i) for i in mine])
            pipe.srem(f"{self.prefix}reqs", *mine)
            pipe.execute()
        return len(mine)

    def reseal_all(self) -> int:
        """Encrypt legacy plaintext values and apply TTLs (one-time migration)."""
        n = 0
        for req in self.all():
            self._write(req)
            n += 1
        return n

    def _user_lock(self, user_id: int):
        return self.r.lock(f"{self.prefix}lock:user:{user_id}", timeout=10, blocking_timeout=10)

    def _request_lock(self, request_id: str):
        return self.r.lock(f"{self.prefix}lock:req:{request_id}", timeout=10, blocking_timeout=10)


def booking_key(user_id: int, service: str, slot_id: str) -> str:
    return f"{user_id}:{service}:{slot_id}"


class Ledger(Protocol):
    """Booking idempotency ledger: BookingLedger (memory) or app.db.ledger.PgBookingLedger."""

    async def claim(self, key: str) -> bool: ...
    async def complete(self, key: str, booking: dict) -> None: ...
    async def release(self, key: str) -> None: ...
    async def get(self, key: str) -> dict | None: ...
    async def in_progress(self, key: str) -> bool: ...
    async def delete_user(self, user_id: int) -> int: ...


class BookingLedger:
    """Idempotency for bookings: one booking per (user, service, slot), even under races.

    In-memory (tests, PERSISTENCE=memory). `app.db.ledger.PgBookingLedger` has the same async
    interface and survives restarts."""

    _IN_PROGRESS = object()

    def __init__(self):
        self._entries: dict[str, object] = {}
        self._lock = threading.Lock()

    async def claim(self, key: str) -> bool:
        with self._lock:
            if key in self._entries:
                return False
            self._entries[key] = self._IN_PROGRESS
            return True

    async def complete(self, key: str, booking: dict) -> None:
        with self._lock:
            self._entries[key] = booking

    async def release(self, key: str) -> None:
        with self._lock:
            if self._entries.get(key) is self._IN_PROGRESS:
                del self._entries[key]

    async def get(self, key: str) -> dict | None:
        v = self._entries.get(key)
        return None if v is None or v is self._IN_PROGRESS else v  # type: ignore[return-value]

    async def delete_user(self, user_id: int) -> int:
        prefix = f"{user_id}:"
        with self._lock:
            mine = [k for k in self._entries if k.startswith(prefix)]
            for k in mine:
                del self._entries[k]
        return len(mine)

    async def in_progress(self, key: str) -> bool:
        return self._entries.get(key) is self._IN_PROGRESS
