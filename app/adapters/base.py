"""SiteAdapter interface shared by deterministic (Playwright) and generic (browser-use) adapters.

Rules enforced here:
- Only hosts in ALLOWED_SITE_HOSTS may be opened (no real third-party sites without approval).
- OTP / CAPTCHA are never solved by the agent: adapters raise NeedsUserInput and wait.
- Paid bookings require payment_confirmed=True, which only comes from a Telegram button press.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlparse

from app.core.config import get_settings


class LoginStatus(StrEnum):
    LOGGED_IN = "logged_in"
    OTP_REQUIRED = "otp_required"


@dataclass(frozen=True)
class SlotInfo:
    id: str
    service: str
    start: datetime
    label: str = ""

    def human(self) -> str:
        return self.label or self.start.strftime("%Y-%m-%d %H:%M")


@dataclass(frozen=True)
class BookingResult:
    ref: str
    slot: SlotInfo
    paid: bool = False


class AdapterError(Exception):
    pass


class SiteNotAllowed(AdapterError):
    pass


class AuthError(AdapterError):
    pass


class SessionExpired(AdapterError):
    pass


class SlotUnavailable(AdapterError):
    pass


class PaymentConfirmationRequired(AdapterError):
    def __init__(self, amount: str = ""):
        super().__init__(f"payment confirmation required {amount}".strip())
        self.amount = amount


@dataclass
class NeedsUserInput(AdapterError):
    """The site asks for something only the human may provide (OTP, CAPTCHA)."""

    kind: str  # "otp" | "captcha"
    message: str = ""
    screenshot: bytes | None = field(default=None, repr=False)

    def __post_init__(self):
        super().__init__(f"{self.kind}: {self.message}")


def ensure_allowed(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host not in get_settings().allowed_site_hosts:
        raise SiteNotAllowed(f"host {host!r} is not approved; ask the owner before adding it")


class SiteAdapter(ABC):
    site_key: str

    @abstractmethod
    async def check_session(self) -> bool:
        """True if the current browser session is logged in."""

    @abstractmethod
    async def login(
        self, username: str, password: str, captcha_answer: str | None = None
    ) -> LoginStatus:
        """Log in with the user's own credentials (used once, never stored)."""

    @abstractmethod
    async def submit_otp(self, code: str) -> None:
        """Submit the OTP the user typed in Telegram."""

    @abstractmethod
    async def list_slots(self, service: str) -> list[SlotInfo]:
        """Free slots for a service, earliest first."""

    @abstractmethod
    async def book(
        self, slot: SlotInfo, full_name: str, payment_confirmed: bool = False
    ) -> BookingResult:
        """Book a slot. Must only be called after the user pressed [Confirm]."""

    @abstractmethod
    async def export_state(self) -> dict:
        """Playwright storage_state to be persisted encrypted."""

    @abstractmethod
    async def close(self) -> None: ...

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()
