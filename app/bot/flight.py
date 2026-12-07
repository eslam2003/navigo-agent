"""Flight assistant (Duffel TEST mode) — SEARCH + DISPLAY offers, then a TEST-mode order.

Telegram-facing logic for /flight and natural-language flight searches. Button/menu steps are
handled deterministically (no LLM); free text is parsed deterministically here too (city map +
the shared date parser). It talks to a `Notifier` and injected async `searcher`/`orderer`, so it is
unit-testable offline without Telegram or HTTP.

Booking (Stage 4): after showing offers, each offer carries a [احجز] button. Pressing it selects
THAT offer (no re-asking which service), shows the details + fixed dummy passenger + a clear test-
mode note, and a confirm button creates a Duffel TEST order and shows the booking reference. It is
idempotent (a second confirm returns the same reference). Live/paid orders are impossible by default
(guarded in the adapter). See docs/duffel-integration-plan.md.
"""

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.adapters.base import AuthError
from app.adapters.duffel_adapter import (
    DuffelAdapter,
    DuffelError,
    DuffelNotConfigured,
    DuffelOffer,
    DuffelOfferExpired,
    DuffelOrder,
    DuffelOrderInvalid,
    DuffelPriceChanged,
    FlightQuery,
)
from app.agent.when import normalize, parse_when
from app.bot.booking import Buttons, Notifier
from app.bot.texts import t
from app.core.audit import audit
from app.core.config import get_settings

log = logging.getLogger(__name__)

# City / airport name -> IATA. Deterministic, no LLM. Keys are lowercased; Arabic and English.
_AIRPORTS: dict[str, str] = {
    "cairo": "CAI", "القاهرة": "CAI", "القاهره": "CAI", "مصر": "CAI",
    "jeddah": "JED", "jedda": "JED", "جدة": "JED", "جده": "JED",
    "mecca": "JED", "makkah": "JED", "مكة": "JED", "مكه": "JED",
    "riyadh": "RUH", "الرياض": "RUH",
    "dammam": "DMM", "الدمام": "DMM",
    "madinah": "MED", "medina": "MED", "المدينة": "MED", "المدينه": "MED",
    "dubai": "DXB", "دبي": "DXB",
    "abu dhabi": "AUH", "abudhabi": "AUH", "ابوظبي": "AUH", "أبوظبي": "AUH",
    "doha": "DOH", "الدوحة": "DOH", "الدوحه": "DOH",
    "kuwait": "KWI", "الكويت": "KWI",
    "istanbul": "IST", "اسطنبول": "IST", "إسطنبول": "IST",
    "alexandria": "HBE", "الاسكندرية": "HBE", "الإسكندرية": "HBE", "اسكندرية": "HBE",
    "sharm": "SSH", "شرم": "SSH", "شرم الشيخ": "SSH",
    "hurghada": "HRG", "الغردقة": "HRG", "الغردقه": "HRG",
    "london": "LHR", "لندن": "LHR",
    "paris": "CDG", "باريس": "CDG",
    "amman": "AMM", "عمان": "AMM", "عمّان": "AMM",
    "beirut": "BEY", "بيروت": "BEY",
}  # fmt: skip
_KNOWN_IATA = set(_AIRPORTS.values())
_IATA = re.compile(r"^[A-Za-z]{3}$")
# Common choices shown as buttons: (code, Arabic, English).
_COMMON = [
    ("CAI", "القاهرة", "Cairo"),
    ("JED", "جدة", "Jeddah"),
    ("RUH", "الرياض", "Riyadh"),
    ("DXB", "دبي", "Dubai"),
    ("MED", "المدينة", "Madinah"),
    ("IST", "اسطنبول", "Istanbul"),
]
# Is this message about flights at all (routing)? Keep it specific so it never steals booking text.
# Besides these keywords, a message naming TWO known airports is treated as a flight route below
# (the mock services — passport/visa/dental — never involve a city pair).
_FLIGHT = re.compile(
    r"(رحلة|رحله|طيران|طيارة|طياره|تذكرة طيران|تذكره طيران|تذكرة طيارة|فلايت"
    r"|flight|airfare|air ?ticket|\bplane\b|\bfly\b)",
    re.I,
)
_PAX = re.compile(
    r"(?:(\d+)\s*(?:راكب|ركاب|افراد|أفراد|فرد|اشخاص|أشخاص|شخص|passengers?|people|persons?|pax|adults?))"
    r"|(فردين|راكبين|شخصين)",
    re.I,
)


def is_flight(text: str) -> bool:
    norm = normalize(text)
    # A flight keyword, OR a route between two distinct known airports (strong flight signal).
    return bool(_FLIGHT.search(norm)) or len(_scan_places(norm)) >= 2


def resolve_place(token: str) -> str | None:
    """A single typed answer -> IATA. Accepts a 3-letter IATA code or a known city name."""
    s = token.strip().lower()
    if _IATA.match(s):
        return s.upper()
    if s in _AIRPORTS:
        return _AIRPORTS[s]
    for name, code in _AIRPORTS.items():
        if name in s:
            return code
    return None


def _scan_places(text: str) -> list[str]:
    """Find known places in free text, in order of appearance (origin first, then destination)."""
    hits: list[tuple[int, str]] = []
    low = text.lower()
    for name, code in _AIRPORTS.items():
        idx = low.find(name)
        if idx >= 0:
            hits.append((idx, code))
    for m in re.finditer(r"\b([A-Za-z]{3})\b", text):
        if m.group(1).upper() in _KNOWN_IATA:
            hits.append((m.start(), m.group(1).upper()))
    hits.sort(key=lambda h: h[0])
    out: list[str] = []
    for _, code in hits:
        if not out or out[-1] != code:
            out.append(code)
    return out


def parse_pax(text: str) -> int | None:
    m = _PAX.search(normalize(text))
    if not m:
        return None
    if m.group(1):
        n = int(m.group(1))
        return n if 1 <= n <= 9 else None
    return 2  # "فردين" / "راكبين"


@dataclass
class FlightDraft:
    origin: str | None = None
    destination: str | None = None
    departure_date: date | None = None
    passengers: int | None = None
    awaiting: str | None = None  # "origin" | "destination" | "date" when we asked the user to type


@dataclass
class FlightResults:
    """The offers shown to a user, kept so an [احجز] button can select one to book."""

    gen: int  # generation token: ties a result message's buttons to THIS search, not a later one
    origin: str
    destination: str
    departure_date: date
    passengers: int
    offers: list[DuffelOffer]
    created_at: float
    booked: dict[str, DuffelOrder] = field(default_factory=dict)  # offer.id -> created order


# Shown offers stay bookable for this long (same as the conversation window).
_RESULTS_TTL_SECONDS = 30 * 60


class FlightAssistant:
    def __init__(
        self,
        notifier: Notifier,
        searcher: Callable[[FlightQuery], Awaitable[list[DuffelOffer]]] | None = None,
        orderer: Callable[[DuffelOffer], Awaitable[DuffelOrder]] | None = None,
        *,
        timezone: str | None = None,
        max_offers: int | None = None,
        clock: Callable[[], float] = time.time,
    ):
        s = get_settings()
        self.notifier = notifier
        self.searcher = searcher or _default_searcher
        self.orderer = orderer or _default_orderer
        self.tz = ZoneInfo(timezone or s.reminder_timezone)
        self.max_offers = max_offers if max_offers is not None else s.duffel_max_offers_shown
        self.clock = clock
        self._drafts: dict[int, FlightDraft] = {}
        self._results: dict[int, FlightResults] = {}
        self._result_seq = 0  # ever-increasing; each search gets a fresh generation token

    def is_active(self, user_id: int) -> bool:
        # Only true while a search is being built (so free text is routed here). Shown results are
        # button-driven, so they do NOT capture free text — that avoids colliding with other flows.
        return user_id in self._drafts

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.tz).date()

    def _now_local(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), self.tz).replace(tzinfo=None)

    # --- entry points ---
    async def start(self, user_id: int, chat_id: int, lang: str, text: str = "") -> None:
        """/flight (optionally with free text) or a detected NL flight message."""
        draft = FlightDraft()
        if text.strip():
            places = _scan_places(normalize(text))
            if places:
                draft.origin = places[0]
            if len(places) > 1:
                draft.destination = places[1]
            when = parse_when(normalize(text), self._now_local())
            if when is not None and when.date() >= self._today():
                draft.departure_date = when.date()
            draft.passengers = parse_pax(text)
        self._drafts[user_id] = draft
        await self._advance(user_id, chat_id, lang)

    async def handle_text(self, user_id: int, chat_id: int, lang: str, text: str) -> bool:
        """A free-text message that belongs to the flight flow. Returns True (owns the message)."""
        draft = self._drafts.get(user_id)
        if draft is None:
            await self.start(user_id, chat_id, lang, text)
            return True
        if draft.awaiting == "origin" or draft.awaiting == "destination":
            code = resolve_place(text)
            if code is None:
                await self.notifier.send(chat_id, t(lang, "flight_unknown_place"))
                return True
            setattr(draft, draft.awaiting, code)
            draft.awaiting = None
            await self._advance(user_id, chat_id, lang)
            return True
        if draft.awaiting == "date":
            when = parse_when(normalize(text), self._now_local())
            if when is None:
                await self.notifier.send(chat_id, t(lang, "flight_unknown_date"))
                return True
            if when.date() < self._today():
                await self.notifier.send(chat_id, t(lang, "flight_date_past"))
                return True
            draft.departure_date = when.date()
            draft.awaiting = None
            await self._advance(user_id, chat_id, lang)
            return True
        # No field awaited: re-parse as a fresh NL search.
        await self.start(user_id, chat_id, lang, text)
        return True

    async def handle_callback(self, user_id: int, chat_id: int, lang: str, data: str) -> None:
        parts = data.split(":")  # fl:<field>:<value>
        if len(parts) < 2 or parts[0] != "fl":
            return
        field = parts[1]
        value = parts[2] if len(parts) > 2 else ""
        if field == "cancel":
            self._drafts.pop(user_id, None)
            await self.notifier.send(chat_id, t(lang, "flight_cancelled"))
            return
        # --- booking (Stage 4): act on an already-shown offer, not the search wizard ---
        # data is fl:book:<gen>:<idx> or fl:confirm:<gen>:<idx>
        if field == "book":
            await self._review_offer(user_id, chat_id, lang, parts[2:])
            return
        if field == "confirm":
            await self._confirm_order(user_id, chat_id, lang, parts[2:])
            return
        if field == "bookcancel":
            await self.notifier.send(chat_id, t(lang, "flight_book_cancelled"))
            return
        draft = self._drafts.setdefault(user_id, FlightDraft())
        if field in ("o", "d"):
            target = "origin" if field == "o" else "destination"
            if value == "x":
                draft.awaiting = target
                await self.notifier.send(chat_id, t(lang, f"flight_type_{target}"))
                return
            setattr(draft, target, value)
        elif field == "t":
            if value == "x":
                draft.awaiting = "date"
                await self.notifier.send(chat_id, t(lang, "flight_type_date"))
                return
            draft.departure_date = self._today() + timedelta(days=int(value))
        elif field == "p":
            draft.passengers = max(1, min(9, int(value)))
        await self._advance(user_id, chat_id, lang)

    def reset_flow(self, user_id: int) -> None:
        """Clear any in-progress flight search (the wizard draft and the shown results). Called when
        another flow starts or on /start, /reset, /cancel, so flight state can't get stuck."""
        self._drafts.pop(user_id, None)
        self._results.pop(user_id, None)

    async def delete_user(self, user_id: int) -> None:
        self.reset_flow(user_id)

    # --- wizard ---
    async def _advance(self, user_id: int, chat_id: int, lang: str) -> None:
        draft = self._drafts[user_id]
        cancel = [(t(lang, "btn_flight_cancel"), "fl:cancel")]
        if draft.origin is None:
            rows = [*self._airport_rows(lang, "o"), cancel]
            await self.notifier.send(chat_id, t(lang, "flight_pick_origin"), rows)
            return
        if draft.destination is None:
            rows = [*self._airport_rows(lang, "d"), cancel]
            await self.notifier.send(chat_id, t(lang, "flight_pick_destination"), rows)
            return
        if draft.departure_date is None:
            rows: Buttons = [
                [
                    (t(lang, "btn_flight_today"), "fl:t:0"),
                    (t(lang, "btn_flight_tomorrow"), "fl:t:1"),
                ],
                [
                    (t(lang, "btn_flight_after"), "fl:t:2"),
                    (t(lang, "btn_flight_week"), "fl:t:7"),
                ],
                [(t(lang, "btn_flight_type"), "fl:t:x")],
                cancel,
            ]
            await self.notifier.send(chat_id, t(lang, "flight_pick_date"), rows)
            return
        if draft.passengers is None:
            rows = [[(str(n), f"fl:p:{n}") for n in (1, 2, 3, 4)], cancel]
            await self.notifier.send(chat_id, t(lang, "flight_pick_pax"), rows)
            return
        await self._run_search(user_id, chat_id, lang, draft)

    def _airport_rows(self, lang: str, field: str) -> Buttons:
        rows: Buttons = []
        row: list[tuple[str, str]] = []
        for code, ar, en in _COMMON:
            name = ar if lang == "ar" else en
            row.append((f"{name} ({code})", f"fl:{field}:{code}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([(t(lang, "btn_flight_type"), f"fl:{field}:x")])
        return rows

    async def _run_search(self, user_id: int, chat_id: int, lang: str, draft: FlightDraft) -> None:
        self._drafts.pop(user_id, None)
        assert draft.origin and draft.destination and draft.departure_date
        pax = draft.passengers or 1
        date_txt = _fmt_date(draft.departure_date)
        try:
            query = FlightQuery(draft.origin, draft.destination, draft.departure_date, pax)
        except ValueError:
            await self.notifier.send(chat_id, t(lang, "flight_error"))
            return
        await self.notifier.send(
            chat_id,
            t(lang, "flight_searching", origin=draft.origin, dest=draft.destination, date=date_txt),
        )
        audit("flight_search", user=user_id, origin=draft.origin, dest=draft.destination, pax=pax)
        try:
            offers = await self.searcher(query)
        except DuffelNotConfigured:
            await self.notifier.send(chat_id, t(lang, "flight_no_token"))
            return
        except (DuffelError, AuthError):
            log.warning("duffel search failed for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "flight_error"))
            return
        except Exception:
            log.exception("unexpected duffel search error for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "flight_error"))
            return
        if not offers:
            await self.notifier.send(
                chat_id,
                t(
                    lang,
                    "flight_no_offers",
                    origin=draft.origin,
                    dest=draft.destination,
                    date=date_txt,
                ),
            )
            return
        shown = offers[: self.max_offers]
        assert draft.origin and draft.destination and draft.departure_date
        self._result_seq += 1
        self._results[user_id] = FlightResults(
            gen=self._result_seq,
            origin=draft.origin,
            destination=draft.destination,
            departure_date=draft.departure_date,
            passengers=draft.passengers or 1,
            offers=shown,
            created_at=self.clock(),
        )
        await self._send_offers(user_id, chat_id, lang, draft, shown, date_txt)

    async def _send_offers(
        self,
        user_id: int,
        chat_id: int,
        lang: str,
        draft: FlightDraft,
        offers: list[DuffelOffer],
        date_txt: str,
    ) -> None:
        pax = draft.passengers or 1
        pax_txt = t(lang, "flight_pax_one") if pax == 1 else t(lang, "flight_pax_many", n=pax)
        lines = [
            t(
                lang,
                "flight_results_head",
                origin=draft.origin,
                dest=draft.destination,
                date=date_txt,
                pax=pax_txt,
            )
        ]
        for n, o in enumerate(offers, 1):
            lines.append(t(lang, "flight_offer", **_offer_fields(o, n, lang)))
        lines.append("")
        lines.append(t(lang, "flight_note_test"))
        # One [احجز N] button per offer: pressing it selects THAT offer for a test booking.
        # The generation token (gen) ties these buttons to THIS result, so an old message's button
        # can never index into a newer search's offers.
        gen = self._results[user_id].gen
        rows: Buttons = [
            [(t(lang, "btn_flight_book", n=i + 1), f"fl:book:{gen}:{i}")]
            for i in range(len(offers))
        ]
        await self.notifier.send(chat_id, "\n".join(lines), rows)

    # --- booking (Stage 4): TEST-mode order, reusing the confirm-button pattern ---
    def _live_results(self, user_id: int) -> FlightResults | None:
        res = self._results.get(user_id)
        if res is None:
            return None
        if self.clock() - res.created_at > _RESULTS_TTL_SECONDS:
            self._results.pop(user_id, None)
            return None
        return res

    def _pick_offer(
        self, user_id: int, parts: list[str]
    ) -> tuple[FlightResults, DuffelOffer, int] | None:
        res = self._live_results(user_id)
        if res is None or len(parts) != 2:
            return None
        try:
            gen, idx = int(parts[0]), int(parts[1])
        except ValueError:
            return None
        if gen != res.gen:  # a button from an older search message
            return None
        try:
            return res, res.offers[idx], idx
        except IndexError:
            return None

    async def _review_offer(self, user_id: int, chat_id: int, lang: str, parts: list[str]) -> None:
        picked = self._pick_offer(user_id, parts)
        if picked is None:
            await self.notifier.send(chat_id, t(lang, "flight_book_expired"))
            return
        res, offer, idx = picked
        if offer.id in res.booked:  # already booked: just re-show the reference (idempotent)
            await self.notifier.send(
                chat_id, t(lang, "flight_already_booked", ref=res.booked[offer.id].ref)
            )
            return
        fields = _offer_fields(offer, idx + 1, lang)
        pax = res.passengers
        pax_txt = t(lang, "flight_pax_one") if pax == 1 else t(lang, "flight_pax_many", n=pax)
        text = t(
            lang,
            "flight_book_review",
            airline=fields["airline"],
            origin=offer.origin,
            dest=offer.destination,
            dep_date=fields["dep_date"],
            dep_time=fields["dep_time"],
            arr_time=fields["arr_time"],
            info=fields["info"],
            price=fields["price"],
            cur=offer.total_currency,
            pax=pax_txt,
        )
        rows: Buttons = [
            [(t(lang, "btn_flight_confirm"), f"fl:confirm:{res.gen}:{idx}")],
            [(t(lang, "btn_flight_book_cancel"), "fl:bookcancel")],
        ]
        await self.notifier.send(chat_id, text, rows)

    async def _confirm_order(self, user_id: int, chat_id: int, lang: str, parts: list[str]) -> None:
        picked = self._pick_offer(user_id, parts)
        if picked is None:
            await self.notifier.send(chat_id, t(lang, "flight_book_expired"))
            return
        res, offer, _ = picked
        if offer.id in res.booked:  # double-press / replay: one order only
            await self.notifier.send(
                chat_id, t(lang, "flight_already_booked", ref=res.booked[offer.id].ref)
            )
            return
        audit("flight_order", user=user_id, origin=offer.origin, dest=offer.destination,
              pax=res.passengers)  # fmt: skip
        await self.notifier.send(chat_id, t(lang, "flight_booking"))
        try:
            order = await self.orderer(offer)
        except DuffelNotConfigured:
            await self.notifier.send(chat_id, t(lang, "flight_no_token"))
            return
        except DuffelOfferExpired:
            await self.notifier.send(chat_id, t(lang, "flight_offer_expired"))
            return
        except DuffelPriceChanged:
            await self.notifier.send(chat_id, t(lang, "flight_price_changed"))
            return
        except DuffelOrderInvalid:
            # A bug in what WE sent (not the user's fault); the adapter already logged the detail.
            log.warning("duffel order payload rejected for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "flight_order_invalid"))
            return
        except (DuffelError, AuthError):
            # The adapter logs the real status/code; keep the user message generic.
            log.warning("duffel order failed for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "flight_order_error"))
            return
        except Exception:
            log.exception("unexpected duffel order error for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "flight_order_error"))
            return
        res.booked[offer.id] = order
        audit("flight_order_done", user=user_id, ref=order.ref)
        await self.notifier.send(
            chat_id,
            t(lang, "flight_booked", ref=order.ref, origin=offer.origin, dest=offer.destination),
        )


# --- formatting helpers ---
def _fmt_date(d: date) -> str:
    return f"{d.day}/{d.month}"


def _fmt_price(amount: str) -> str:
    try:
        v = float(amount)
    except ValueError:
        return amount
    return f"{int(v):,}" if v == int(v) else f"{v:,.2f}"


def _offer_fields(o: DuffelOffer, n: int, lang: str) -> dict:
    stops = t(lang, "flight_stops_direct") if o.stops == 0 else t(lang, "flight_stops_n", n=o.stops)
    info_parts = []
    if o.duration_minutes:
        info_parts.append(
            t(lang, "flight_dur_hm", h=o.duration_minutes // 60, m=o.duration_minutes % 60)
        )
    info_parts.append(stops)
    return {
        "n": n,
        "airline": o.airline,
        "dep_date": _fmt_date(o.departure.date()),
        "dep_time": o.departure.strftime("%H:%M"),
        "arr_time": o.arrival.strftime("%H:%M"),
        "info": " • ".join(info_parts),
        "price": _fmt_price(o.total_amount),
        "cur": o.total_currency,
    }


async def _default_searcher(query: FlightQuery) -> list[DuffelOffer]:
    """Real Duffel search (TEST mode). Only reached when a test token is configured."""
    adapter = DuffelAdapter(query)
    try:
        return await adapter.search(query)
    finally:
        await adapter.close()


async def _default_orderer(offer: DuffelOffer) -> DuffelOrder:
    """Real Duffel order (TEST mode). confirm_real_money stays False -> no paid orders."""
    adapter = DuffelAdapter()
    try:
        return await adapter.create_order(offer)
    finally:
        await adapter.close()
