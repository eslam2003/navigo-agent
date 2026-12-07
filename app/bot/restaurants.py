"""Restaurant discovery assistant (OpenStreetMap — Overpass + Nominatim). DISCOVERY ONLY: the bot
never books.

Telegram-facing logic for /restaurants and natural-language restaurant searches. Parsing is
deterministic (no LLM): we pull out an optional cuisine, a "near me" intent, and the location (a
city/area name or a shared Telegram location). OSM needs a point to search around, so a search
either geocodes the area name (Nominatim) or uses the shared coordinates. Each result carries a
[🔔 remind-me] button that creates a MANUAL reminder (the Rawdah reminder pattern, reused via
ReminderStore) with the restaurant name + map link — the user books the table themselves.

OSM has no ratings or price level, so results show name, cuisine, address, opening hours (when a
mapper filled them in) and a map link.
"""

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from app.adapters.osm_adapter import (
    OsmAdapter,
    OsmError,
    OsmGeocodeError,
    OsmQuery,
    OsmRateLimited,
    OsmUnreachable,
    Restaurant,
)
from app.agent.reminders import Reminder, ReminderStore, new_id
from app.agent.when import normalize, parse_when
from app.bot.booking import Buttons, Notifier
from app.bot.texts import fmt_when, t
from app.core.audit import audit
from app.core.config import get_settings

log = logging.getLogger(__name__)

# Is this message about restaurants/dining at all (routing)? Keep it specific so it never steals
# other flows' text.
_RESTAURANT = re.compile(r"(مطعم|مطاعم|restaurants?\b|dining|eatery|eateries|diner)", re.I)
_NEAR_ME = re.compile(
    r"(قريب|قريبة|قريبه|جنبي|حوالي|حواليا|قربي|near\s*me|nearby|around\s*me|close\s*to\s*me)", re.I
)

# Cuisine words -> OSM `cuisine` tag value. First match wins. No match -> no cuisine filter.
_CUISINES: tuple[tuple[str, str], ...] = (
    ("seafood", r"سي\s*فود|سيفود|بحري|بحرية|مأكولات\s*بحرية|سمك|seafood|fish"),
    ("pizza", r"بيتزا|بتزا|pizza"),
    ("burger", r"برجر|برغر|همبرجر|burger"),
    ("italian", r"ايطالي|إيطالي|طلياني|italian"),
    ("lebanese", r"لبناني|لبنانية|شامي|lebanese"),
    ("egyptian", r"مصري|مصرية|بلدي|كشري|egyptian|koshary"),
    ("chicken", r"فراخ|بروست|دجاج|chicken|broast"),
    ("chinese", r"صيني|صينية|chinese"),
    ("indian", r"هندي|هندية|indian"),
    ("japanese", r"ياباني|يابانية|سوشي|sushi|japanese"),
    ("turkish", r"تركي|تركية|turkish"),
    ("american", r"امريكي|أمريكي|american"),
    ("asian", r"اسيوي|آسيوي|asian"),
    ("grill", r"مشوي|مشويات|جريل|grill|bbq|باربكيو"),
    ("coffee_shop", r"كافيه|كوفي\s*شوب|coffee\s*shop|cafe|café"),
    ("dessert", r"حلويات|ديزيرت|dessert|sweets"),
)
_CUISINE_RES = tuple((val, re.compile(pat, re.I)) for val, pat in _CUISINES)

# Filler words stripped when extracting the location text ("italian في دبي" -> "دبي").
_FILLER = re.compile(
    r"(عايز|عاوز|محتاج|ابحث|دوّر|دورلي|لو\s*سمحت|من\s*فضلك|اكل|أكل|فطار|غدا|عشا|"
    r"في|فى|بتاع|بتاعت|حوالين|جنب|اقرب|أقرب|best|good|some|find|show|me|near|in|at|the|a)\b",
    re.I,
)

# Relative-location markers: everything from the marker on is a landmark, not the area name
# ("زهراء المعادي بجوار كارفور المعادي" -> "زهراء المعادي").
_LANDMARK = re.compile(
    r"(بجوار|جوار|بجانب|جنب|قرب|بالقرب\s*من|قريب\s*من|امام|أمام|خلف|ورا|وراء|"
    r"next\s*to|near|beside|behind|opposite|in\s*front\s*of)",
    re.I,
)

# Famous neighborhoods -> the big city Nominatim certainly knows. Last-resort geocode fallback so a
# detailed Egyptian address still lands on a point close to what the user meant.
_CITY_HINTS: tuple[tuple[str, str], ...] = (
    (
        r"معادي|زهراء\s*المعادي|التجمع|القاهرة\s*الجديدة|مدينتي|الرحاب|مصر\s*الجديدة|"
        r"مدينة\s*نصر|المهندسين|الدقي|الزمالك|وسط\s*البلد|حلوان|المعصرة|maadi|cairo",
        "القاهرة",
    ),
    (r"الشيخ\s*زايد|اكتوبر|أكتوبر|الهرم|فيصل|الجيزة|giza|october", "الجيزة"),
    (r"سموحة|سيدي\s*جابر|العجمي|المنتزه|الاسكندرية|الإسكندرية|alexandria", "الإسكندرية"),
)
_CITY_RES = tuple((re.compile(p, re.I), city) for p, city in _CITY_HINTS)

# A short message that only cancels the in-progress restaurant flow.
_CANCEL = re.compile(
    r"^\s*(الغاء|إلغاء|الغ|كنسل|بطّل|بطل|سيبك|cancel|stop|nvm|never\s*mind)\s*$", re.I
)
# A thanks/acknowledgement ("تمام شكرا", "ok thanks") — the user is done, not naming a city. We must
# never geocode this as a place. Matches one or more ack words (so multi-word combos count too).
_ACK = re.compile(
    r"^\s*(?:(?:تمام|تمم|ماشي|اوك|أوك|اوكي|حاضر|تسلم|شكرا|شكرًا|شكراً|متشكر|ميرسي|"
    r"ok|okay|thanks|thank|you|thx|great|cool|done|no)[\s!.؟،]*)+$",
    re.I,
)

# Questions ABOUT the already-shown results (not a new area to search). OSM carries no menus and no
# prices, so we answer these honestly instead of geocoding the question text as if it were a place.
_MENU_Q = re.compile(
    r"منيو|مينو|قائم[ةه]\s*(الطعام|الاكل|الأكل)|الاصناف|الأصناف|اكل\s*اي[هة]|بياكلوا|"
    r"menu|dishes?|food\s*list",
    re.I,
)
_PRICE_Q = re.compile(
    r"بكام|السعر|الاسعار|الأسعار|ارخص|أرخص|اغلى|أغلى|تكلفة|price|prices|cost|cheap|how\s*much",
    re.I,
)
_HOURS_Q = re.compile(
    r"فاتح|فاتح[ةه]|مفتوح|بيفتح|بيقفل|مقفول|مواعيد|open\s*now|opening\s*hours|still\s*open|closed",
    re.I,
)
# "the first / second one", "number 2" — a reference to a specific shown result.
_ORDINAL = re.compile(
    r"الاولاني|الاول|الأول|التاني|الثاني|التالت|الثالث|الرابع|الخامس|"
    r"\bfirst\b|\bsecond\b|\bthird\b|رقم\s*[0-9٠-٩]+|number\s*[0-9]+",
    re.I,
)
# "these / those / the ones above" — a reference to the shown set as a whole.
_THESE = re.compile(r"\bدول\b|\bدي\b|المطعم\s*ده|اللي\s*فوق|these|those|the\s*ones?", re.I)

# Signals that a message is a NEW search, not a question about the shown list: the collective
# "restaurants" word, or a location (a preposition + an area that isn't a results reference).
_SEARCH_WORD = re.compile(r"مطاعم|restaurants\b|eateries|\bdining\b", re.I)
_LOC_PREP = re.compile(r"(?:^|\s)(?:في|فى|قرب|جنب|حوالين|in|at|near|around)\s+(.+)", re.I)
_REF_HEAD = re.compile(r"^(المطعم|المطاعم|ده|دي|دول|الاول|الأول|التاني|الثاني)\b", re.I)


def _has_location(text: str) -> bool:
    """A location preposition + an area name (not 'in this restaurant' / 'the first one')."""
    m = _LOC_PREP.search(text)
    if not m:
        return False
    tail = m.group(1).strip()
    return bool(tail) and not _REF_HEAD.match(tail)


def _looks_like_search(text: str) -> bool:
    """True when the text names a place or asks for restaurants (plural) — a NEW search wins over
    any question-about-results reading. When unsure we prefer searching the named place."""
    return bool(_SEARCH_WORD.search(text)) or _has_location(text)


_ORDINAL_WORDS: tuple[tuple[str, int], ...] = (
    ("الاولاني", 0), ("الأول", 0), ("الاول", 0), ("first", 0),
    ("الثاني", 1), ("التاني", 1), ("second", 1),
    ("الثالث", 2), ("التالت", 2), ("third", 2),
    ("الرابع", 3), ("fourth", 3),
    ("الخامس", 4), ("fifth", 4),
)  # fmt: skip
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _is_results_question(text: str) -> bool:
    """True when the message asks about the shown restaurants (menu/price/hours/"the first one")
    rather than naming a new place to search."""
    if _MENU_Q.search(text) or _PRICE_Q.search(text):
        return True  # menus/prices are never a place name
    if _ORDINAL.search(text) or _THESE.search(text):
        return True  # references a specific shown result
    # Bare hours question ("مفتوح دلوقتي؟") — but "مطاعم فاتحة في دبي" is a real search, not this.
    return bool(_HOURS_Q.search(text) and not is_restaurant(text))


def _question_kind(text: str) -> str:
    if _MENU_Q.search(text) or _PRICE_Q.search(text):
        return "menu"
    if _HOURS_Q.search(text):
        return "hours"
    return "unknown"


def _referenced_index(text: str, count: int) -> int | None:
    """Which shown result the user means ("الأول" -> 0, "رقم 2" -> 1). None if unspecified."""
    for word, idx in _ORDINAL_WORDS:
        if re.search(rf"\b{word}\b" if word.isascii() else word, text, re.I):
            return idx if 0 <= idx < count else None
    m = re.search(r"(?:رقم|number)\s*([0-9]+)", text.translate(_AR_DIGITS), re.I)
    if m:
        idx = int(m.group(1)) - 1
        return idx if 0 <= idx < count else None
    return None


_RESULTS_TTL_SECONDS = 30 * 60


def is_restaurant(text: str) -> bool:
    return bool(_RESTAURANT.search(text))


def _is_cancel(text: str) -> bool:
    return bool(_CANCEL.match(text))


def _is_ack(text: str) -> bool:
    return bool(_ACK.match(text))


def _area_candidates(area: str) -> list[str]:
    """Progressively simpler geocode candidates: the area as given, then with any landmark clause
    stripped, then the big city it belongs to. Tried in order until one resolves."""
    area = re.sub(r"\s+", " ", area).strip()
    out: list[str] = []

    def add(candidate: str) -> None:
        candidate = candidate.strip(" ،,")
        if candidate and candidate not in out:
            out.append(candidate)

    if area:
        add(area)
        add(_LANDMARK.split(area, maxsplit=1)[0])  # drop "... بجوار <landmark>"
    for rx, city in _CITY_RES:
        if rx.search(area):
            add(city)
            break
    return out


def _cuisine(text: str) -> str | None:
    for val, rx in _CUISINE_RES:
        if rx.search(text):
            return val
    return None


def _extract_area(text: str) -> str:
    """Best-effort location text: drop restaurant/cuisine/near-me/filler words, keep the rest."""
    out = _RESTAURANT.sub(" ", text)
    out = _NEAR_ME.sub(" ", out)
    for _, rx in _CUISINE_RES:
        out = rx.sub(" ", out)
    out = _FILLER.sub(" ", out)
    return re.sub(r"\s+", " ", out).strip()


@dataclass
class _Pending:
    """A search waiting for the user to supply a location (city text or a shared location)."""

    cuisine: str | None


@dataclass
class RestResults:
    gen: int  # ties a result message's buttons to THIS search
    restaurants: list[Restaurant]
    created_at: float


class RestaurantAssistant:
    def __init__(
        self,
        store: ReminderStore,
        notifier: Notifier,
        searcher: Callable[[OsmQuery], Awaitable[list[Restaurant]]] | None = None,
        *,
        timezone: str | None = None,
        horizon_days: int | None = None,
        max_per_user: int | None = None,
        clock: Callable[[], float] = time.time,
    ):
        s = get_settings()
        self.store = store
        self.notifier = notifier
        self.searcher = searcher or _default_searcher
        self.tz = ZoneInfo(timezone or s.reminder_timezone)
        self.horizon_days = horizon_days or s.reminder_horizon_days
        self.max_per_user = max_per_user or s.reminder_max_per_user
        self.clock = clock
        self._results: dict[int, RestResults] = {}
        self._awaiting_location: dict[int, _Pending] = {}
        self._pending_reminder: dict[int, tuple[str, str]] = {}  # uid -> (name, maps_url)
        self._result_seq = 0

    def is_active(self, user_id: int) -> bool:
        # Owns free text only while we asked a follow-up (a city, or a reminder time).
        return user_id in self._awaiting_location or user_id in self._pending_reminder

    def owns_text(self, user_id: int, text: str) -> bool:
        """Should this message be routed to the restaurant assistant? While a follow-up is pending,
        when it asks about restaurants, or when it's a question about a still-live result list (so a
        bare 'منيو الاكل' is caught the first time instead of falling through to the LLM)."""
        if self.is_active(user_id) or is_restaurant(text):
            return True
        return self._live_results(user_id) is not None and _is_results_question(text)

    # --- timezone helpers ---
    def _now_local(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), self.tz).replace(tzinfo=None)

    def _to_epoch(self, naive_local: datetime) -> float:
        return naive_local.replace(tzinfo=self.tz).timestamp()

    def _local(self, epoch: float) -> datetime:
        return datetime.fromtimestamp(epoch, self.tz).replace(tzinfo=None)

    # --- entry points ---
    async def show_prompt(self, chat_id: int, lang: str) -> None:
        await self.notifier.send(chat_id, t(lang, "rest_prompt"))

    async def handle_text(self, user_id: int, chat_id: int, lang: str, text: str) -> None:
        if user_id in self._pending_reminder:
            if _is_cancel(text) or _is_ack(text):  # "تمام شكرا" -> stop waiting for a reminder time
                self._pending_reminder.pop(user_id, None)
                await self.notifier.send(chat_id, t(lang, "rest_cancelled"))
                return
            await self._set_reminder(user_id, chat_id, lang, text)
            return

        pending = self._awaiting_location.get(user_id)

        # A NEW search always wins: naming a place or asking for "مطاعم" is never a question about
        # the old list. This stops "مطاعم بروست في المعادي" from re-showing another city's results.
        if _looks_like_search(text):
            self._awaiting_location.pop(user_id, None)
            await self.start(user_id, chat_id, lang, text)
            return

        if pending is not None:
            # A cancel or a thanks/ack ("تمام شكرا") exits the flow — never geocoded as a place.
            if _is_cancel(text) or _is_ack(text):
                self._awaiting_location.pop(user_id, None)
                await self.notifier.send(chat_id, t(lang, "rest_cancelled"))
                return
            # A cuisine switch mid-flow ("سي فود") re-parses from scratch.
            if _cuisine(text) is not None:
                self._awaiting_location.pop(user_id, None)
                await self.start(user_id, chat_id, lang, text)
                return
            # A menu/price/hours question while we wait for a location — answer it, stay waiting.
            # (Ordinal/"these" refs are excluded here: "التجمع التاني" is an AREA, not "result #2".)
            if _MENU_Q.search(text) or _PRICE_Q.search(text) or _HOURS_Q.search(text):
                await self._answer_results_question(user_id, chat_id, lang, text)
                return
            # Otherwise the whole message is the location/area we asked for.
            self._awaiting_location.pop(user_id, None)
            area = _extract_area(text) or text.strip()
            await self._run_search(
                user_id, chat_id, lang, OsmQuery(area=area, cuisine=pending.cuisine)
            )
            return

        # Not awaiting a location: a question about the still-live result list is answered honestly
        # (menu/price/hours/"the first one"), never geocoded as a new place.
        if self._live_results(user_id) is not None and _is_results_question(text):
            await self._answer_results_question(user_id, chat_id, lang, text)
            return
        await self.start(user_id, chat_id, lang, text)

    async def start(self, user_id: int, chat_id: int, lang: str, text: str) -> None:
        """A fresh restaurant search from /restaurants text or a detected NL message."""
        text = text.strip()
        if not text:
            await self.show_prompt(chat_id, lang)
            return
        cuisine = _cuisine(text)
        area = _extract_area(text)
        if _NEAR_ME.search(text) or not area:
            # "near me", or no usable location in the text: ask for a location (or a city name).
            self._awaiting_location[user_id] = _Pending(cuisine)
            await self.notifier.send(chat_id, t(lang, "rest_need_location"))
            return
        await self._run_search(user_id, chat_id, lang, OsmQuery(area=area, cuisine=cuisine))

    async def handle_location(
        self, user_id: int, chat_id: int, lang: str, latitude: float, longitude: float
    ) -> None:
        pending = self._awaiting_location.pop(user_id, None)
        query = OsmQuery(
            cuisine=pending.cuisine if pending else None,
            latitude=latitude,
            longitude=longitude,
        )
        await self._run_search(user_id, chat_id, lang, query)

    async def handle_callback(self, user_id: int, chat_id: int, lang: str, data: str) -> None:
        parts = data.split(":")  # rst:rem:<gen>:<idx>
        if len(parts) != 4 or parts[0] != "rst" or parts[1] != "rem":
            return
        res = self._live_results(user_id)
        if res is None:
            await self.notifier.send(chat_id, t(lang, "rest_expired"))
            return
        try:
            gen, idx = int(parts[2]), int(parts[3])
            rest = res.restaurants[idx]
        except (ValueError, IndexError):
            await self.notifier.send(chat_id, t(lang, "rest_expired"))
            return
        if gen != res.gen:
            await self.notifier.send(chat_id, t(lang, "rest_expired"))
            return
        if self.store.count_active(user_id, topic="restaurant") >= self.max_per_user:
            await self.notifier.send(chat_id, t(lang, "rest_rem_limit", n=self.max_per_user))
            return
        self._pending_reminder[user_id] = (rest.name, rest.maps_url)
        await self.notifier.send(chat_id, t(lang, "rest_rem_when", name=rest.name))

    def reset_flow(self, user_id: int) -> None:
        """Clear all in-progress restaurant state (awaiting a location, a pending reminder time, and
        the live result list). Called when another flow starts or on /start, /reset, /cancel, so the
        search can't get stuck and swallow unrelated messages. Saved reminders are NOT touched."""
        self._results.pop(user_id, None)
        self._awaiting_location.pop(user_id, None)
        self._pending_reminder.pop(user_id, None)

    async def delete_user(self, user_id: int) -> None:
        self.reset_flow(user_id)

    async def deliver(self, event: dict) -> None:
        """Render a restaurant `reminder_due` event (bot-side consumer)."""
        chat_id, lang = event.get("chat_id"), event.get("lang", "ar")
        if chat_id is None:
            return
        note = event.get("note") or ""
        await self.notifier.send(chat_id, t(lang, "rest_rem_due", note=note))
        audit("restaurant_reminder_delivered", user=event.get("user_id"))

    # --- internals ---
    def _live_results(self, user_id: int) -> RestResults | None:
        res = self._results.get(user_id)
        if res is None:
            return None
        if self.clock() - res.created_at > _RESULTS_TTL_SECONDS:
            self._results.pop(user_id, None)
            return None
        return res

    async def _answer_results_question(
        self, user_id: int, chat_id: int, lang: str, text: str
    ) -> None:
        """Honestly answer a question about the shown results (OSM has no menus/prices), then
        re-share the relevant restaurant(s) + map link so the user can check for themselves."""
        key = {"menu": "rest_q_menu", "hours": "rest_q_hours"}.get(
            _question_kind(text), "rest_q_unknown"
        )
        await self.notifier.send(chat_id, t(lang, key))
        res = self._live_results(user_id)
        if res is None:
            return
        idx = _referenced_index(text, len(res.restaurants))
        if idx is not None:
            r = res.restaurants[idx]
            rows: Buttons = [[(t(lang, "btn_rest_remind", n=idx + 1), f"rst:rem:{res.gen}:{idx}")]]
            await self.notifier.send(chat_id, _fmt_restaurant(r, idx + 1), rows)
        else:
            await self._send_results(user_id, chat_id, lang, res.restaurants)

    async def _typing(self, chat_id: int) -> None:
        action = getattr(self.notifier, "chat_action", None)
        if action is not None:
            await action(chat_id, "typing")

    async def _typing_loop(self, chat_id: int) -> None:
        """Keep the Telegram 'typing…' indicator alive while a (possibly slow) search runs."""
        if getattr(self.notifier, "chat_action", None) is None:
            return
        with contextlib.suppress(asyncio.CancelledError):
            while True:
                await asyncio.sleep(4)  # the indicator expires after ~5s, so refresh it
                await self._typing(chat_id)

    async def _search_point(self, query: OsmQuery) -> tuple[list[Restaurant], bool]:
        """Search one resolved place. If a cuisine filter (maybe not an OSM tag, e.g. بروست) matches
        nothing, drop it and return all restaurants in that area, flagged so the caller can say so —
        never another area's results."""
        results = await self.searcher(query)
        if not results and query.cuisine:
            relaxed = await self.searcher(replace(query, cuisine=None))
            if relaxed:
                return relaxed, True
        return results, False

    async def _resolve_search(self, query: OsmQuery) -> tuple[list[Restaurant], bool]:
        """Run the search, geocoding progressively simpler candidates (landmark-stripped, then the
        big city) when the exact place can't be resolved. Returns (results, cuisine_dropped). Only
        geocode misses advance to the next candidate; busy/unreachable errors propagate."""
        if query.has_point:
            return await self._search_point(query)
        last_geo: OsmGeocodeError | None = None
        for area in _area_candidates(query.area):
            try:
                return await self._search_point(
                    OsmQuery(area=area, cuisine=query.cuisine, radius_m=query.radius_m)
                )
            except OsmGeocodeError as e:
                last_geo = e
        raise last_geo or OsmGeocodeError(f"no match for area: {query.area!r}")

    async def _run_search(self, user_id: int, chat_id: int, lang: str, query: OsmQuery) -> None:
        # The search is terminal: whatever happens we do NOT stay "waiting for a location", so a
        # failure never swallows a later unrelated message (the user restarts with a new "مطاعم").
        self._awaiting_location.pop(user_id, None)
        # Immediate feedback: the free Overpass server can be slow, so warn up front and keep the
        # typing indicator going until the search returns.
        await self.notifier.send(chat_id, t(lang, "rest_searching"))
        await self._typing(chat_id)  # show "typing…" right away
        audit("restaurant_search", user=user_id)
        typing = asyncio.ensure_future(self._typing_loop(chat_id))
        cuisine_dropped = False
        try:
            results, cuisine_dropped = await self._resolve_search(query)
        except OsmGeocodeError:
            await self.notifier.send(chat_id, t(lang, "rest_geocode_fail"))
            return
        except OsmUnreachable as e:
            log.warning("osm unreachable for user=%s: %s: %s", user_id, type(e).__name__, e)
            await self.notifier.send(chat_id, t(lang, "rest_unreachable"))
            return
        except OsmRateLimited:
            await self.notifier.send(chat_id, t(lang, "rest_busy"))
            return
        except OsmError as e:
            log.warning("osm search failed for user=%s: %s: %s", user_id, type(e).__name__, e)
            await self.notifier.send(chat_id, t(lang, "rest_error"))
            return
        except Exception:
            log.exception("unexpected osm error for user=%s", user_id)
            await self.notifier.send(chat_id, t(lang, "rest_error"))
            return
        finally:
            typing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await typing
        if not results:
            await self.notifier.send(chat_id, t(lang, "rest_no_results"))
            return
        if cuisine_dropped:  # requested cuisine isn't a map tag: we fell back to all in the area
            await self.notifier.send(chat_id, t(lang, "rest_cuisine_unavailable"))
        self._result_seq += 1
        self._results[user_id] = RestResults(
            gen=self._result_seq, restaurants=results, created_at=self.clock()
        )
        await self._send_results(user_id, chat_id, lang, results)

    async def _send_results(
        self, user_id: int, chat_id: int, lang: str, results: list[Restaurant]
    ) -> None:
        gen = self._results[user_id].gen
        lines = [t(lang, "rest_results_head")]
        for n, r in enumerate(results, 1):
            lines.append(_fmt_restaurant(r, n))
        lines.append("")
        lines.append(t(lang, "rest_attribution"))  # OSM (ODbL) attribution required
        rows: Buttons = [
            [(t(lang, "btn_rest_remind", n=i + 1), f"rst:rem:{gen}:{i}")]
            for i in range(len(results))
        ]
        await self.notifier.send(chat_id, "\n".join(lines), rows)

    async def _set_reminder(self, user_id: int, chat_id: int, lang: str, text: str) -> None:
        name, link = self._pending_reminder[user_id]
        when = parse_when(normalize(text), self._now_local())
        if when is None:
            await self.notifier.send(chat_id, t(lang, "rest_rem_needs_time"))
            return
        epoch = self._to_epoch(when)
        now = self.clock()
        if epoch <= now:
            await self.notifier.send(chat_id, t(lang, "rest_rem_past"))
            return
        if epoch > now + self.horizon_days * 86400:
            await self.notifier.send(chat_id, t(lang, "rest_rem_too_far", days=self.horizon_days))
            return
        self._pending_reminder.pop(user_id, None)
        note = f"{name}\n{link}".strip()
        self.store.add(
            Reminder(
                id=new_id(),
                user_id=user_id,
                chat_id=chat_id,
                kind="once",
                fire_at=epoch,
                lang=lang,
                note=note,
                topic="restaurant",
            )
        )
        audit("restaurant_reminder_set", user=user_id)
        await self.notifier.send(
            chat_id,
            t(lang, "rest_rem_set", name=name, when=fmt_when(self._local(epoch), lang)),
        )


# --- formatting ---
def _fmt_restaurant(r: Restaurant, n: int) -> str:
    head = f"{n}. 🍽️ {r.name}"
    meta = f"   {r.cuisine}" if r.cuisine else ""
    hours = f"   🕒 {r.hours}" if r.hours else ""
    addr = f"   📍 {r.address}" if r.address else ""
    link = f"   🗺️ {r.maps_url}" if r.maps_url else ""
    return "\n".join(x for x in (head, meta, hours, addr, link) if x)


async def _default_searcher(query: OsmQuery) -> list[Restaurant]:
    """Real OpenStreetMap search (keyless). Always available — no configuration required."""
    adapter = OsmAdapter()
    try:
        return await adapter.search(query)
    finally:
        await adapter.close()
