"""In-memory SiteAdapter for flow tests (no browser)."""

from datetime import datetime, timedelta

from app.adapters.base import (
    AuthError,
    BookingResult,
    LoginStatus,
    NeedsUserInput,
    PaymentConfirmationRequired,
    SessionExpired,
    SiteAdapter,
    SlotInfo,
    SlotUnavailable,
)

BASE = datetime(2026, 12, 1, 9, 0)


class FakeSite:
    """Shared 'server' state, so several adapters (tasks) see the same slots/bookings."""

    def __init__(self, slots: dict[str, list[int]] | None = None, fee_services=("visa",)):
        self.slots: dict[str, SlotInfo] = {}
        self.booked: dict[str, str] = {}
        self.fee_services = set(fee_services)
        self.captcha = False
        self.otp = "123456"
        self.book_calls = 0
        self.logins: list[tuple[str, str]] = []
        for svc, hours in (slots or {}).items():
            for h in hours:
                self.add(svc, h)

    def add(self, service: str, hours_from_base: int) -> SlotInfo:
        s = SlotInfo(id=f"{service}-{hours_from_base}", service=service,
                     start=BASE + timedelta(hours=hours_from_base))  # fmt: skip
        self.slots[s.id] = s
        return s


class FakeAdapter(SiteAdapter):
    site_key = "mock"

    def __init__(self, site: FakeSite, storage_state: dict | None = None):
        self.site = site
        self.logged_in = bool(storage_state and storage_state.get("ok"))
        self.otp_pending = False
        self.closed = False

    async def check_session(self) -> bool:
        return self.logged_in

    async def login(self, username, password, captcha_answer=None):
        if self.site.captcha and captcha_answer != "human":
            raise NeedsUserInput("captcha", "type human", b"png")
        self.site.logins.append((username, "<redacted>"))
        if (username, password) != ("demo", "demo123"):
            raise AuthError("Invalid credentials.")
        self.otp_pending = True
        return LoginStatus.OTP_REQUIRED

    async def submit_otp(self, code):
        if not self.otp_pending or code != self.site.otp:
            raise AuthError("wrong OTP")
        self.otp_pending, self.logged_in = False, True

    async def list_slots(self, service):
        if not self.logged_in:
            raise SessionExpired("x")
        free = [s for s in self.site.slots.values() if s.id not in self.site.booked]
        return sorted((s for s in free if s.service == service), key=lambda s: s.start)

    async def book(self, slot, full_name, payment_confirmed=False):
        if not self.logged_in:
            raise SessionExpired("x")
        if slot.id in self.site.booked or slot.id not in self.site.slots:
            raise SlotUnavailable(slot.id)
        if slot.service in self.site.fee_services and not payment_confirmed:
            raise PaymentConfirmationRequired("150", "EGP")
        self.site.book_calls += 1
        ref = f"MB-{len(self.site.booked) + 1:04d}"
        self.site.booked[slot.id] = ref
        return BookingResult(ref=ref, slot=slot, paid=payment_confirmed)

    async def export_state(self):
        return {"ok": self.logged_in}

    async def close(self):
        self.closed = True
