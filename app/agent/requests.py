"""Booking requests and the booking idempotency ledger.

In-memory for now; Phase 7 moves both to Postgres with the same interface.
"""

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime

from app.agent.intent import BookingIntent

ACTIVE_STATUSES = {
    "searching",
    "awaiting_login",
    "awaiting_confirmation",
    "awaiting_payment",
    "monitoring_pending",
    "monitoring",
}
TERMINAL_STATUSES = {"booked", "cancelled", "failed", "no_slots"}


@dataclass
class BookingRequest:
    id: str
    user_id: int
    intent: BookingIntent
    status: str = "searching"
    created_at: datetime = field(default_factory=datetime.now)
    task_id: str | None = None
    booking_ref: str | None = None

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES


def request_key(user_id: int, i: BookingIntent) -> tuple:
    """Two requests with the same key are the same request (finalization is idempotent)."""
    return (user_id, i.site, i.service, i.earliest, i.latest, i.date_flexible, i.time_of_day)


class RequestStore:
    def __init__(self):
        self._by_id: dict[str, BookingRequest] = {}
        self._lock = threading.Lock()

    def create_or_get(self, user_id: int, intent: BookingIntent) -> tuple[BookingRequest, bool]:
        key = request_key(user_id, intent)
        with self._lock:
            for r in self._by_id.values():
                if r.active and request_key(r.user_id, r.intent) == key:
                    if intent.monitor_if_none and not r.intent.monitor_if_none:
                        r.intent.monitor_if_none = True
                    return r, False
            req = BookingRequest(
                id=secrets.token_hex(4), user_id=user_id, intent=intent.model_copy()
            )
            req.task_id = req.id
            self._by_id[req.id] = req
            return req, True

    def find_active(self, user_id: int, intent: BookingIntent) -> BookingRequest | None:
        key = request_key(user_id, intent)
        return next(
            (
                r
                for r in self._by_id.values()
                if r.active and request_key(r.user_id, r.intent) == key
            ),
            None,
        )

    def get(self, request_id: str) -> BookingRequest | None:
        return self._by_id.get(request_id)

    def update(self, request_id: str, **fields) -> BookingRequest | None:
        req = self._by_id.get(request_id)
        if req:
            for k, v in fields.items():
                setattr(req, k, v)
        return req

    def active(self, user_id: int) -> list[BookingRequest]:
        return sorted(
            (r for r in self._by_id.values() if r.user_id == user_id and r.active),
            key=lambda r: r.created_at,
        )

    def with_status(self, status: str) -> list[BookingRequest]:
        return [r for r in self._by_id.values() if r.status == status]


def booking_key(user_id: int, service: str, slot_id: str) -> str:
    return f"{user_id}:{service}:{slot_id}"


class BookingLedger:
    """Idempotency for bookings: one booking per (user, service, slot), even under races."""

    _IN_PROGRESS = object()

    def __init__(self):
        self._entries: dict[str, object] = {}
        self._lock = threading.Lock()

    def claim(self, key: str) -> bool:
        with self._lock:
            if key in self._entries:
                return False
            self._entries[key] = self._IN_PROGRESS
            return True

    def complete(self, key: str, booking: dict) -> None:
        with self._lock:
            self._entries[key] = booking

    def release(self, key: str) -> None:
        with self._lock:
            if self._entries.get(key) is self._IN_PROGRESS:
                del self._entries[key]

    def get(self, key: str) -> dict | None:
        v = self._entries.get(key)
        return None if v is None or v is self._IN_PROGRESS else v  # type: ignore[return-value]

    def in_progress(self, key: str) -> bool:
        return self._entries.get(key) is self._IN_PROGRESS
