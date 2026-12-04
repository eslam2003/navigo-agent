"""Flight search assistant (Duffel TEST mode) — SEARCH + DISPLAY only, no booking.

Telegram-facing logic for /flight and natural-language flight searches. Button/menu steps are
handled deterministically (no LLM); free text is parsed deterministically here too (city map +
the shared date parser). It talks to a `Notifier` and an injected async `searcher`, so it is unit-
testable offline without Telegram or HTTP.

Booking is NOT part of this: it only searches offers and shows them. See
docs/duffel-integration-plan.md.
"""

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.adapters.base import AuthError
from app.adapters.duffel_adapter import (
    DuffelAdapter,
    DuffelError,
    DuffelNotConfigured,
    DuffelOffer,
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
_FLIGHT = re.compile(
    r"(رحلة|رحله|طيران|تذكرة طيران|تذكره طيران|فلايت|flight|airfare|\bfly\b)", re.I
)
_PAX = re.compile(
    r"(?:(\d+)\s*(?:راكب|ركاب|افراد|أفراد|فرد|اشخاص|أشخاص|شخص|passengers?|people|persons?|pax|adults?))"
    r"|(فردين|راكبين|شخصين)",
    re.I,
)


def is_flight(text: str) -> bool:
    return bool(_FLIGHT.search(text))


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


class FlightAssistant:
    def __init__(
        self,
        notifier: Notifier,
        searcher: Callable[[FlightQuery], Awaitable[list[DuffelOffer]]] | None = None,
        *,
        timezone: str | None = None,
        max_offers: int | None = None,
        clock: Callable[[], float] = time.time,
    ):
        s = get_settings()
        self.notifier = notifier
        self.searcher = searcher or _default_searcher
        self.tz = ZoneInfo(timezone or s.reminder_timezone)
        self.max_offers = max_offers if max_offers is not None else s.duffel_max_offers_shown
        self.clock = clock
        self._drafts: dict[int, FlightDraft] = {}

    def is_active(self, user_id: int) -> bool:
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

    async def delete_user(self, user_id: int) -> None:
        self._drafts.pop(user_id, None)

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
        await self._send_offers(chat_id, lang, draft, offers[: self.max_offers], date_txt)

    async def _send_offers(
        self, chat_id: int, lang: str, draft: FlightDraft, offers: list[DuffelOffer], date_txt: str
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
        await self.notifier.send(chat_id, "\n".join(lines))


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
