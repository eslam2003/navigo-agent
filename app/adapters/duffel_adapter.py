"""Duffel flights adapter — Stage 3: SEARCH + DISPLAY offers only (TEST MODE ONLY).

See docs/duffel-integration-plan.md. This adapter is an HTTP API client (httpx), not a browser:
no Playwright session, no OTP, no CAPTCHA. The API token IS the session.

HARD RULES enforced here:
- TEST MODE ONLY: the configured token must start with ``duffel_test_``. A live token
  (``duffel_live_...``) or any other shape is rejected on construction. Live booking is NOT wired.
- NO BOOKING yet: ``book()`` always raises ``AdapterError``. Only offer search is implemented.
- The token is read via ``get_settings()`` at the point of use and never logged (also masked by the
  logging redaction filter).
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx

from app.adapters.base import (
    AdapterError,
    AuthError,
    BookingResult,
    LoginStatus,
    SiteAdapter,
    SlotInfo,
)
from app.core.config import get_settings

log = logging.getLogger(__name__)

_IATA = re.compile(r"^[A-Za-z]{3}$")
_TEST_PREFIX = "duffel_test_"
_ISO_DUR = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?")


class DuffelError(AdapterError):
    """A Duffel API call failed or returned something unusable."""


class DuffelNotConfigured(DuffelError):
    """No Duffel TEST token is configured (DUFFEL_TEST_TOKEN unset)."""


@dataclass(frozen=True)
class FlightQuery:
    """A one-way flight search. IATA codes are 3 letters; passengers 1..9."""

    origin: str
    destination: str
    departure_date: date
    passengers: int = 1
    cabin_class: str = "economy"

    def __post_init__(self) -> None:
        if not _IATA.match(self.origin) or not _IATA.match(self.destination):
            raise ValueError("origin/destination must be 3-letter IATA codes")
        if self.origin.upper() == self.destination.upper():
            raise ValueError("origin and destination must differ")
        if not (1 <= self.passengers <= 9):
            raise ValueError("passengers must be between 1 and 9")
        object.__setattr__(self, "origin", self.origin.upper())
        object.__setattr__(self, "destination", self.destination.upper())

    def body(self) -> dict:
        """Duffel offer-request payload."""
        return {
            "data": {
                "slices": [
                    {
                        "origin": self.origin,
                        "destination": self.destination,
                        "departure_date": self.departure_date.isoformat(),
                    }
                ],
                "passengers": [{"type": "adult"} for _ in range(self.passengers)],
                "cabin_class": self.cabin_class,
            }
        }


@dataclass(frozen=True)
class DuffelOffer:
    """A parsed offer, ready for the bot to display. No raw API text reaches the user."""

    id: str
    airline: str
    origin: str
    destination: str
    departure: datetime
    arrival: datetime
    stops: int
    duration_minutes: int | None
    total_amount: str
    total_currency: str
    passengers: int = 1
    _raw_amount: float = field(default=0.0, repr=False)


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _duration_minutes(iso: str | None) -> int | None:
    if not iso:
        return None
    m = _ISO_DUR.fullmatch(iso)
    if not m or not (m.group(1) or m.group(2)):
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def parse_offers(data: dict, passengers: int = 1) -> list[DuffelOffer]:
    """Map a Duffel offer-request response to sorted (cheapest-first) DuffelOffer list."""
    offers: list[DuffelOffer] = []
    for off in (data.get("data") or {}).get("offers") or []:
        slices = off.get("slices") or []
        if not slices:
            continue
        sl = slices[0]
        segs = sl.get("segments") or []
        if not segs:
            continue
        dep = _dt(segs[0].get("departing_at"))
        arr = _dt(segs[-1].get("arriving_at"))
        if dep is None or arr is None:
            continue
        amount = off.get("total_amount") or "0"
        try:
            raw = float(amount)
        except ValueError:
            raw = float("inf")
        offers.append(
            DuffelOffer(
                id=off.get("id", ""),
                airline=(off.get("owner") or {}).get("name") or "—",
                origin=(sl.get("origin") or {}).get("iata_code") or "",
                destination=(sl.get("destination") or {}).get("iata_code") or "",
                departure=dep,
                arrival=arr,
                stops=max(0, len(segs) - 1),
                duration_minutes=_duration_minutes(sl.get("duration")),
                total_amount=amount,
                total_currency=off.get("total_currency") or "",
                passengers=passengers,
                _raw_amount=raw,
            )
        )
    offers.sort(key=lambda o: o._raw_amount)
    return offers


class DuffelAdapter(SiteAdapter):
    """Search Duffel flight offers in TEST mode. Booking is intentionally not implemented."""

    site_key = "duffel"

    def __init__(
        self,
        query: FlightQuery | None = None,
        *,
        token: str | None = None,
        base_url: str | None = None,
        version: str | None = None,
        client: httpx.AsyncClient | None = None,
        max_offers: int | None = None,
    ):
        s = get_settings()
        tok = token
        if tok is None and s.duffel_test_token is not None:
            tok = s.duffel_test_token.get_secret_value()
        if not tok:
            raise DuffelNotConfigured("DUFFEL_TEST_TOKEN is not set")
        if not tok.startswith(_TEST_PREFIX):
            # Fail closed: live/unknown tokens are never used (booking + live are not wired).
            raise DuffelError(
                "refusing a non-test Duffel token: TEST MODE ONLY "
                "(token must start with duffel_test_)"
            )
        self.query = query
        self._token = tok
        self._max_offers = max_offers if max_offers is not None else s.duffel_max_offers_shown
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url or s.duffel_base_url,
            timeout=s.duffel_timeout_seconds,
        )
        self._headers = {
            "Authorization": f"Bearer {tok}",
            "Duffel-Version": version or s.duffel_version,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    # --- public search API (used by the flight feature) ---
    async def search(self, query: FlightQuery | None = None) -> list[DuffelOffer]:
        q = query or self.query
        if q is None:
            raise DuffelError("no FlightQuery given")
        try:
            resp = await self._client.post(
                "/air/offer_requests",
                params={"return_offers": "true"},
                json=q.body(),
                headers=self._headers,
            )
        except httpx.HTTPError as e:
            raise DuffelError(f"Duffel request failed: {type(e).__name__}") from e
        if resp.status_code in (401, 403):
            raise AuthError("Duffel rejected the token")
        if resp.status_code >= 400:
            raise DuffelError(f"Duffel returned HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as e:
            raise DuffelError("Duffel returned non-JSON") from e
        offers = parse_offers(data, passengers=q.passengers)
        return offers[: self._max_offers]

    # --- SiteAdapter interface ---
    async def check_session(self) -> bool:
        """True if the configured test token is valid (cheap authenticated call)."""
        try:
            resp = await self._client.get(
                "/air/airlines", params={"limit": "1"}, headers=self._headers
            )
        except httpx.HTTPError:
            return False
        return resp.status_code == 200

    async def login(self, username, password, captcha_answer=None) -> LoginStatus:
        raise AdapterError("Duffel uses an API token, not interactive login")

    async def submit_otp(self, code: str) -> None:
        raise AdapterError("Duffel has no OTP step")

    async def list_slots(self, service: str) -> list[SlotInfo]:
        """Interface-compliant view of offers as slots (for future booking/monitoring reuse)."""
        offers = await self.search(self.query)
        return [
            SlotInfo(
                id=o.id,
                service="flight",
                start=o.departure,
                label=f"{o.origin}→{o.destination} {o.total_amount} {o.total_currency}",
            )
            for o in offers
        ]

    async def book(
        self, slot: SlotInfo, full_name: str, payment_confirmed: bool = False
    ) -> BookingResult:
        # Stage 3 is search-only. Booking stays disabled until the owner approves it (and live
        # mode / real money protections are added). Fail loudly rather than silently.
        raise AdapterError("Duffel booking is not enabled yet (search-only). Approval required.")

    async def export_state(self) -> dict:
        return {}  # no browser storage_state

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
