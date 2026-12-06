"""Duffel flights adapter — Stage 4: SEARCH + DISPLAY offers + create a TEST-mode order.

See docs/duffel-integration-plan.md. This adapter is an HTTP API client (httpx), not a browser:
no Playwright session, no OTP, no CAPTCHA. The API token IS the session.

HARD RULES enforced here:
- TEST MODE by default: the configured token must start with ``duffel_test_``. A live token
  (``duffel_live_...``) is refused on construction unless ``duffel_live_enabled`` is True; any other
  shape is always refused. With the default settings a paid (live) order is impossible.
- ``create_order()`` places a flight order. In TEST mode it spends no real money and uses fixed
  dummy passenger data (no real PII). A live order additionally requires ``confirm_real_money=True``
  AND ``duffel_live_enabled`` — two independent gates — so it can never happen by default.
- ``book()`` (the SiteAdapter/LangGraph entry point) stays disabled: flights are driven by the
  dedicated FlightAssistant, not the graph, so ``book()`` always raises.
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

# Fixed dummy passenger data for TEST mode — NO real PII is ever collected or sent. Duffel validates
# these fields strictly: given_name/family_name must be LETTERS ONLY (no digits), and phone_number
# must pass Duffel's own validator (a bare +44770090xxxx test number is rejected). Values below are
# verified to be accepted by the test airline (ZZ).
_DUMMY_PASSENGER = {
    "title": "mr",
    "gender": "m",
    "family_name": "Traveller",
    "born_on": "1990-01-01",
    "email": "test@example.com",
    "phone_number": "+442080160508",
}
# Letters-only given names so multiple travellers on one order are still distinct.
_GIVEN_NAMES = ["Alex", "Sam", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Drew"]


class DuffelError(AdapterError):
    """A Duffel API call failed or returned something unusable."""


class DuffelNotConfigured(DuffelError):
    """No Duffel TEST token is configured (DUFFEL_TEST_TOKEN unset)."""


class DuffelOfferExpired(DuffelError):
    """The selected offer is no longer available (offers go stale) — re-search is required."""


class DuffelPriceChanged(DuffelError):
    """The offer re-priced between search and order; the shown price no longer holds."""


class DuffelOrderInvalid(DuffelError):
    """Duffel rejected the order payload (validation) — a bug in what we sent, not the user."""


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
    passenger_ids: tuple[str, ...] = ()  # offer-request passenger ids, needed to create an order
    _raw_amount: float = field(default=0.0, repr=False)


@dataclass(frozen=True)
class DuffelOrder:
    """A created order. ``ref`` is the airline PNR (Duffel ``booking_reference``)."""

    id: str
    ref: str
    total_amount: str
    total_currency: str
    passengers: int
    live_mode: bool = False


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


def _passenger_ids(offer: dict, request_ids: tuple[str, ...]) -> tuple[str, ...]:
    """Each offer references the offer-request passenger ids; fall back to request-level ones."""
    ids = tuple(p.get("id", "") for p in (offer.get("passengers") or []) if p.get("id"))
    return ids or request_ids


def parse_offers(data: dict, passengers: int = 1) -> list[DuffelOffer]:
    """Map a Duffel offer-request response to sorted (cheapest-first) DuffelOffer list."""
    body = data.get("data") or {}
    request_ids = tuple(p.get("id", "") for p in (body.get("passengers") or []) if p.get("id"))
    offers: list[DuffelOffer] = []
    for off in body.get("offers") or []:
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
                passenger_ids=_passenger_ids(off, request_ids),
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
        self._is_test = tok.startswith(_TEST_PREFIX)
        if not self._is_test and not s.duffel_live_enabled:
            # Fail closed: a non-test token is refused unless the owner explicitly enabled live.
            raise DuffelError(
                "refusing a non-test Duffel token: TEST MODE ONLY by default "
                "(token must start with duffel_test_; set DUFFEL_LIVE_ENABLED=true to allow live)"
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
            "Accept-Encoding": "gzip",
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

    def _order_body(
        self, offer: DuffelOffer, amount: str, currency: str, passenger_ids: tuple[str, ...]
    ) -> dict:
        """Build the create-order payload with FIXED dummy passengers (TEST mode: no real PII)."""
        ids = (
            passenger_ids
            or offer.passenger_ids
            or tuple(f"pas_{i}" for i in range(offer.passengers))
        )
        passengers = [
            {"id": pid, "given_name": _GIVEN_NAMES[i % len(_GIVEN_NAMES)], **_DUMMY_PASSENGER}
            for i, pid in enumerate(ids)
        ]
        return {
            "data": {
                "type": "instant",
                "selected_offers": [offer.id],
                "payments": [{"type": "balance", "currency": currency, "amount": amount}],
                "passengers": passengers,
            }
        }

    async def _refresh_offer(self, offer: DuffelOffer) -> tuple[str, str, tuple[str, ...]]:
        """Re-fetch the chosen offer just before ordering: Duffel offers go stale and RE-PRICE, so
        we pay the current price. Returns (amount, currency, passenger_ids). Expired -> raises."""
        try:
            resp = await self._client.get(f"/air/offers/{offer.id}", headers=self._headers)
        except httpx.HTTPError as e:
            raise DuffelError(f"Duffel offer refresh failed: {type(e).__name__}") from e
        if resp.status_code in (404, 410):
            raise DuffelOfferExpired("offer no longer available")
        if resp.status_code in (401, 403):
            raise AuthError("Duffel rejected the token")
        if resp.status_code >= 400:
            raise DuffelError(f"Duffel offer refresh returned HTTP {resp.status_code}")
        data = (resp.json() or {}).get("data") or {}
        amount = data.get("total_amount") or offer.total_amount
        currency = data.get("total_currency") or offer.total_currency
        ids = tuple(p.get("id", "") for p in (data.get("passengers") or []) if p.get("id"))
        return amount, currency, (ids or offer.passenger_ids)

    def _order_error(self, resp: httpx.Response) -> DuffelError:
        """Log the REAL Duffel error (status + type + code + title; NO token, no PII) and map it
        to a specific exception so the user gets the right next step."""
        try:
            errors = (resp.json() or {}).get("errors") or []
        except ValueError:
            errors = []
        err = errors[0] if errors else {}
        code = (err.get("code") or "").lower()
        etype = (err.get("type") or "").lower()
        pointer = ((err.get("source") or {}).get("pointer") or "").lower()
        title = err.get("title") or ""
        log.warning(
            "duffel order rejected: status=%s type=%s code=%s title=%s pointer=%s",
            resp.status_code, etype, code, title, pointer,
        )  # fmt: skip
        blob = f"{code} {pointer} {title.lower()}"
        if resp.status_code in (404, 410) or "no_longer_available" in code or "not_found" in code:
            return DuffelOfferExpired("offer expired")
        if any(k in blob for k in ("price", "amount", "total_amount")):
            return DuffelPriceChanged("offer price changed")
        if etype == "validation_error":
            return DuffelOrderInvalid(f"validation error: {code or 'unknown'}")
        return DuffelError(f"Duffel order returned HTTP {resp.status_code}")

    async def create_order(
        self, offer: DuffelOffer, *, confirm_real_money: bool = False
    ) -> DuffelOrder:
        """Create a flight order for a parsed offer.

        TEST mode spends no real money. A LIVE order is refused unless BOTH the token is live with
        ``duffel_live_enabled`` (checked on construction) AND ``confirm_real_money=True`` here — two
        independent gates, so a paid order is impossible by default.
        """
        if not self._is_test and not confirm_real_money:
            # Second gate: never place a real-money order without an explicit confirmation.
            raise DuffelError(
                "refusing a live Duffel order without an explicit real-money confirmation"
            )
        if not offer.id:
            raise DuffelError("offer has no id; re-search before ordering")
        # Re-fetch the offer so we pay the CURRENT price (offers re-price) and detect expiry early.
        amount, currency, passenger_ids = await self._refresh_offer(offer)
        try:
            resp = await self._client.post(
                "/air/orders",
                json=self._order_body(offer, amount, currency, passenger_ids),
                headers=self._headers,
            )
        except httpx.HTTPError as e:
            raise DuffelError(f"Duffel order failed: {type(e).__name__}") from e
        if resp.status_code in (401, 403):
            raise AuthError("Duffel rejected the token")
        if resp.status_code >= 400:
            raise self._order_error(resp)
        try:
            data = (resp.json() or {}).get("data") or {}
        except ValueError as e:
            raise DuffelError("Duffel returned non-JSON") from e
        ref = data.get("booking_reference") or ""
        if not ref:
            raise DuffelError("Duffel order has no booking_reference")
        return DuffelOrder(
            id=data.get("id", ""),
            ref=ref,
            total_amount=data.get("total_amount") or amount,
            total_currency=data.get("total_currency") or currency,
            passengers=offer.passengers,
            live_mode=bool(data.get("live_mode")),
        )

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
