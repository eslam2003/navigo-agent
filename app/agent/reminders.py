"""Rawdah reminder store (shared by the bot and the Celery worker).

A reminder is the user's OWN note to themselves about their manual Rawdah booking in the Nusuk
app. This module never contacts Nusuk (or any site); it only schedules Telegram messages.

Two kinds:
- "once":     a single reminder the user set for a date/time ("فكرني بكرة ٩ الصبح").
- "previsit": once the user tells us their confirmed permit time, we remind them a few hours and
  then an hour before it (offsets from settings). `offsets_hours` holds the remaining lead times,
  largest first; `fire_at` is always `permit_at - offsets_hours[0] * 3600`.

Storage mirrors RedisRequestStore: JSON values, Fernet-encrypted at rest (reminders hold a chat
id and the user's note), finished ones expire after FINISHED_REQUEST_TTL_DAYS. Firing is
at-most-once per stage (a crash between advance and publish drops that one message rather than
sending it twice).
"""

import json
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, fields

ACTIVE = "active"
DONE = "done"
CANCELLED = "cancelled"


@dataclass
class Reminder:
    id: str
    user_id: int
    chat_id: int
    kind: str  # "once" | "previsit"
    fire_at: float  # epoch seconds of the next message
    lang: str = "ar"
    note: str = ""
    topic: str = "rawdah"  # feature that owns it ("rawdah" | "restaurant"): routes delivery/listing
    permit_at: float | None = None  # previsit: the confirmed permit time (epoch)
    offsets_hours: list[float] = field(default_factory=list)  # previsit: remaining lead times
    status: str = ACTIVE
    created_at: float = field(default_factory=time.time)

    @property
    def active(self) -> bool:
        return self.status == ACTIVE

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str | bytes) -> "Reminder":
        d = json.loads(raw)
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Fired:
    """A reminder stage that just came due (what the worker hands the bot to render)."""

    reminder: Reminder
    lead_hours: float | None  # previsit: hours before the permit; None for a one-off


class ReminderStore:
    """In-memory implementation (tests / single process)."""

    def __init__(self):
        self._data: dict[str, str] = {}
        self._mutex = threading.RLock()

    # ---------------------------------------------------------------- primitives
    def _read(self, rid: str) -> str | None:
        return self._data.get(rid)

    def _write(self, r: Reminder) -> None:
        self._data[r.id] = r.to_json()

    def _all_raw(self) -> list[str]:
        return list(self._data.values())

    def _remove(self, rid: str) -> None:
        self._data.pop(rid, None)

    def _lock(self, rid: str):
        return self._mutex

    # ---------------------------------------------------------------- API
    def get(self, rid: str) -> Reminder | None:
        raw = self._read(rid)
        return Reminder.from_json(raw) if raw else None

    def all(self) -> list[Reminder]:
        return [Reminder.from_json(r) for r in self._all_raw()]

    def add(self, r: Reminder) -> Reminder:
        self._write(r)
        return r

    def list_active(self, user_id: int, topic: str | None = None) -> list[Reminder]:
        return sorted(
            (
                r
                for r in self.all()
                if r.user_id == user_id and r.active and (topic is None or r.topic == topic)
            ),
            key=lambda r: r.fire_at,
        )

    def count_active(self, user_id: int, topic: str | None = None) -> int:
        return sum(
            1
            for r in self.all()
            if r.user_id == user_id and r.active and (topic is None or r.topic == topic)
        )

    def cancel(self, user_id: int, rid: str) -> Reminder | None:
        with self._lock(rid):
            r = self.get(rid)
            if r is None or r.user_id != user_id or not r.active:
                return None
            r.status = CANCELLED
            self._write(r)
            return r

    def delete_user(self, user_id: int) -> int:
        with self._mutex:
            mine = [r.id for r in self.all() if r.user_id == user_id]
            for rid in mine:
                self._remove(rid)
        return len(mine)

    def due(self, now: float) -> list[Reminder]:
        return sorted(
            (r for r in self.all() if r.active and r.fire_at <= now),
            key=lambda r: r.fire_at,
        )

    def fire_due(self, now: float, max_batch: int = 50) -> list[Fired]:
        """Advance every due reminder one stage and return what to send. Done under a per-reminder
        lock so a reminder fires at most once even if two scanners overlap."""
        out: list[Fired] = []
        for r in self.due(now)[:max_batch]:
            fired = self._claim(r.id, now)
            if fired is not None:
                out.append(fired)
        return out

    def _claim(self, rid: str, now: float) -> Fired | None:
        with self._lock(rid):
            r = self.get(rid)
            if r is None or not r.active or r.fire_at > now:
                return None
            if r.kind == "previsit" and r.offsets_hours:
                lead = r.offsets_hours[0]
                remaining = r.offsets_hours[1:]
                if remaining and r.permit_at is not None:
                    r.offsets_hours = remaining
                    r.fire_at = r.permit_at - remaining[0] * 3600
                else:
                    r.status = DONE
            else:
                lead = None
                r.status = DONE
            self._write(r)
            return Fired(reminder=r, lead_hours=lead)


class RedisReminderStore(ReminderStore):
    """Shared store for the bot and the worker. Values are Fernet-encrypted at rest."""

    def __init__(self, redis_client, prefix: str = "navigo:", finished_ttl: int | None = None):
        super().__init__()
        self.r = redis_client
        self.prefix = prefix
        if finished_ttl is None:
            from app.core.config import get_settings

            finished_ttl = get_settings().finished_request_ttl_days * 86400
        self.finished_ttl = finished_ttl

    def _key(self, rid: str) -> str:
        return f"{self.prefix}rem:{rid}"

    def _index(self) -> str:
        return f"{self.prefix}rems"

    @staticmethod
    def _open(raw: str | bytes | None) -> str | None:
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode()
        if raw.startswith("{"):  # legacy plaintext (should not occur; reminders are new)
            return raw
        from app.core.crypto import fernet

        return fernet().decrypt(raw.encode()).decode()

    @staticmethod
    def _seal(r: Reminder) -> str:
        from app.core.crypto import fernet

        return fernet().encrypt(r.to_json().encode()).decode()

    def _read(self, rid: str) -> str | None:
        return self._open(self.r.get(self._key(rid)))

    def _write(self, r: Reminder) -> None:
        pipe = self.r.pipeline()
        pipe.set(self._key(r.id), self._seal(r), ex=None if r.active else self.finished_ttl)
        pipe.sadd(self._index(), r.id)
        pipe.execute()

    def _remove(self, rid: str) -> None:
        pipe = self.r.pipeline()
        pipe.delete(self._key(rid))
        pipe.srem(self._index(), rid)
        pipe.execute()

    def _all_raw(self) -> list[str]:
        ids = sorted(self.r.smembers(self._index()))
        if not ids:
            return []
        values = self.r.mget([self._key(i) for i in ids])
        expired = [i for i, v in zip(ids, values, strict=True) if v is None]
        if expired:
            self.r.srem(self._index(), *expired)
        return [self._open(v) for v in values if v is not None]

    def delete_user(self, user_id: int) -> int:
        mine = [r.id for r in self.all() if r.user_id == user_id]
        if mine:
            pipe = self.r.pipeline()
            pipe.delete(*[self._key(i) for i in mine])
            pipe.srem(self._index(), *mine)
            pipe.execute()
        return len(mine)

    def _lock(self, rid: str):
        return self.r.lock(f"{self.prefix}lock:rem:{rid}", timeout=10, blocking_timeout=10)


def new_id() -> str:
    return secrets.token_hex(4)
