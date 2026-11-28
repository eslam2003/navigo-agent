"""In-memory state for the mock booking site. Reset via the admin API."""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class Service:
    code: str
    name: str
    fee: int  # 0 = free; >0 requires explicit payment confirmation on the form


@dataclass
class Slot:
    id: str
    service: str
    start: datetime
    booked_ref: str | None = None


@dataclass
class Booking:
    ref: str
    username: str
    slot_id: str
    full_name: str
    paid: bool
    created_at: datetime


@dataclass
class State:
    users: dict[str, str] = field(default_factory=dict)  # username -> password (mock only)
    services: dict[str, Service] = field(default_factory=dict)
    slots: dict[str, Slot] = field(default_factory=dict)
    bookings: dict[str, Booking] = field(default_factory=dict)
    pending_otp: dict[str, tuple[str, str]] = field(
        default_factory=dict
    )  # pre-token -> (user, otp)
    last_otp: dict[str, str] = field(default_factory=dict)  # username -> last OTP (admin view)
    sessions: dict[str, tuple[str, datetime]] = field(default_factory=dict)  # token -> (user, exp)
    captcha_enabled: bool = False
    session_ttl: timedelta = timedelta(hours=8)

    def reset(self, seed_slots: bool = True) -> None:
        self.users = {"demo": "demo123", "alice": "alice123"}
        self.services = {
            "passport": Service("passport", "Passport Renewal", 0),
            "visa": Service("visa", "Visa Appointment", 150),
            "dental": Service("dental", "Dental Check-up", 0),
        }
        self.slots.clear()
        self.bookings.clear()
        self.pending_otp.clear()
        self.last_otp.clear()
        self.sessions.clear()
        self.captcha_enabled = False
        self.session_ttl = timedelta(hours=8)
        if seed_slots:
            base = datetime.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
            for svc, offsets in {"passport": [2, 5, 26], "dental": [3, 28], "visa": []}.items():
                for h in offsets:
                    self.add_slot(svc, base + timedelta(hours=h))

    def add_slot(self, service: str, start: datetime) -> Slot:
        slot = Slot(id=secrets.token_hex(4), service=service, start=start)
        self.slots[slot.id] = slot
        return slot

    def free_slots(self, service: str) -> list[Slot]:
        return sorted(
            (s for s in self.slots.values() if s.service == service and s.booked_ref is None),
            key=lambda s: s.start,
        )

    def new_session(self, username: str) -> str:
        token = secrets.token_urlsafe(24)
        self.sessions[token] = (username, datetime.now() + self.session_ttl)
        return token

    def user_for(self, token: str | None) -> str | None:
        if not token or token not in self.sessions:
            return None
        user, exp = self.sessions[token]
        if exp < datetime.now():
            del self.sessions[token]
            return None
        return user


STATE = State()
STATE.reset()
