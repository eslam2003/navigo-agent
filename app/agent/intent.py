"""Natural-language request (+ short conversation context) -> structured BookingIntent.

At most one LLM call per user message. The LLM only extracts fields; every reply text shown to the
user is a fixed template (so tone/dialect stay under our control). If the LLM is unavailable, a
keyword heuristic keeps the bot usable and merges follow-ups into the previous intent.
"""

import json
import logging
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ValidationError

from app.agent.catalog import DEFAULT_SITE, SITES
from app.agent.llm import LLMError, LLMProvider

log = logging.getLogger(__name__)

Action = Literal["book", "monitor", "ask_availability", "status", "cancel", "help", "unknown"]


class BookingIntent(BaseModel):
    action: Action = "unknown"
    service: str | None = None  # catalog code
    service_text: str | None = None  # the user's own words for the service
    site: str = DEFAULT_SITE
    earliest: date | None = None
    latest: date | None = None
    date_flexible: bool = False  # "nearest / any date"
    time_of_day: Literal["any", "morning", "afternoon", "evening"] = "any"
    monitor_if_none: bool = False
    language: Literal["ar", "en"] = "en"

    @property
    def has_date_preference(self) -> bool:
        return self.date_flexible or self.earliest is not None or self.latest is not None


SYSTEM_PROMPT = """You extract a booking request into JSON. You never book anything and never write
replies to the user. Return ONLY a JSON object with these keys:
- action: "book" (find and book a slot), "monitor" (only watch and notify),
  "ask_availability" (user asks when/which slots exist, e.g. "امتى؟", "when?"),
  "status" (their tasks/bookings), "cancel" (stop a task), "help", "unknown".
- service: a service code from the catalog, or null.
- service_text: the user's own words for the service, or null.
- site: site key from the catalog (default "{default_site}").
- earliest, latest: ISO dates (YYYY-MM-DD) or null. Today is {today} ({weekday}).
  Resolve relative dates ("tomorrow", "next week", "بكرة", "الأسبوع الجاي", "يوم الخميس").
- date_flexible: true if the user accepts the nearest/any date ("أقرب ميعاد", "أي يوم", "nearest").
- time_of_day: "any" | "morning" | "afternoon" | "evening".
- monitor_if_none: true if the user wants monitoring/notification when nothing is free
  ("لو مفيش راقب وبلغني"). true for action "monitor".
- language: "ar" if the user writes Arabic, else "en".

CONVERSATION CONTEXT: the user may be answering a previous question or refining the previous
request. Return the FULL updated request: start from the previous request and override only what
the new message changes. Keep the previous action unless the user clearly asks for something else.

Catalog:
{catalog}
"""

USER_TEMPLATE = """Previous request (JSON or null): {previous}
Question the bot is waiting for an answer to: {pending}
Recent conversation:
{history}

New user message: {text}"""


def _catalog_text() -> str:
    lines = []
    for site in SITES.values():
        lines.append(f'site "{site.key}" ({site.name}):')
        for s in site.services:
            lines.append(f'  - code "{s.code}": {s.name} (aka: {", ".join(s.aliases)})')
    return "\n".join(lines)


def _validate(raw: dict) -> BookingIntent:
    intent = BookingIntent.model_validate(raw)
    site = SITES.get(intent.site) or SITES[DEFAULT_SITE]
    intent.site = site.key
    if intent.service and intent.service not in {s.code for s in site.services}:
        intent.service = None
    if intent.action == "monitor":
        intent.monitor_if_none = True
    return intent


# ------------------------------------------------------------------ heuristic fallback

_AR = re.compile(r"[؀-ۿ]")
_MONITOR = re.compile(
    r"(monitor|watch|notify|alert|راقب|بلغ|بلّغ|نبه|نبّه|تابع|لو مفيش|لو ملقيتش)", re.I
)
_BOOK = re.compile(r"(book|reserve|appointment|احجز|حجز|ميعاد|موعد)", re.I)
_STATUS = re.compile(r"(status|my tasks|my bookings|حالة|طلباتي|حجوزاتي)", re.I)
_CANCEL = re.compile(r"(cancel|stop|الغ|إلغ|وقف)", re.I)
_WHEN = re.compile(r"(امتى|امتي|إمتى|إمتي|متى|when|available|المواعيد المتاحة|فيه مواعيد)", re.I)
_FLEX = re.compile(
    r"(أقرب|اقرب|nearest|earliest|soonest|أي ميعاد|اي ميعاد|أي يوم|اي يوم|any)", re.I
)
_TOMORROW = re.compile(r"(بكرة|بكره|بكرا|tomorrow)", re.I)
_TODAY = re.compile(r"(النهارده|النهاردة|today)", re.I)
_NEXT_WEEK = re.compile(r"(الأسبوع الجاي|الاسبوع الجاي|الأسبوع اللي جاي|next week)", re.I)
_TIMES = {
    "morning": re.compile(r"(الصبح|صباح|morning)", re.I),
    "afternoon": re.compile(r"(بعد الضهر|بعد الظهر|afternoon)", re.I),
    "evening": re.compile(r"(بالليل|المسا|مساء|evening|night)", re.I),
}


def _heuristic_fields(text: str, today: date) -> dict:
    low = text.lower()
    out: dict = {"language": "ar" if _AR.search(text) else "en"}
    for site in SITES.values():
        for s in site.services:
            if any(a.lower() in low for a in (*s.aliases, s.code, s.name)):
                out["service"] = s.code
                break
    if _FLEX.search(text):
        out["date_flexible"] = True
    if _TOMORROW.search(text):
        out["earliest"] = out["latest"] = today + timedelta(days=1)
    elif _TODAY.search(text):
        out["earliest"] = out["latest"] = today
    elif _NEXT_WEEK.search(text):
        start = today + timedelta(days=7 - today.weekday())
        out["earliest"], out["latest"] = start, start + timedelta(days=6)
    for tod, rx in _TIMES.items():
        if rx.search(text):
            out["time_of_day"] = tod
    if _MONITOR.search(text):
        out["monitor_if_none"] = True
    return out


def heuristic_parse(
    text: str, previous: BookingIntent | None = None, today: date | None = None
) -> BookingIntent:
    """Keyword fallback used only when the LLM is unavailable. Merges into `previous`."""
    today = today or date.today()
    fields = _heuristic_fields(text, today)
    if _STATUS.search(text):
        action = "status"
    elif _CANCEL.search(text):
        action = "cancel"
    elif _WHEN.search(text) and previous:
        action = "ask_availability"
    elif _BOOK.search(text) or (fields.get("service") and not fields.get("monitor_if_none")):
        action = "book"
    elif fields.get("monitor_if_none"):
        action = "monitor"
    else:
        action = "unknown"

    if previous and previous.action in ("book", "monitor") and action in ("unknown", "book"):
        # A follow-up refining the previous request ("جواز سفر", "بكرة الصبح").
        merged = previous.model_dump()
        merged.update(fields)
        merged["language"] = previous.language if not _AR.search(text) else "ar"
        return _validate(merged)
    if previous and action == "ask_availability":
        merged = previous.model_dump()
        merged.update(fields)
        merged["action"] = "ask_availability"
        return _validate(merged)
    return _validate({"action": action, **fields})


async def parse_intent(
    text: str,
    llm: LLMProvider | None,
    today: date | None = None,
    *,
    previous: BookingIntent | None = None,
    pending: str | None = None,
    history: str = "",
) -> tuple[BookingIntent, str]:
    """Returns (intent, source) where source is "llm" or "heuristic"."""
    today = today or date.today()
    if llm is not None:
        system = SYSTEM_PROMPT.format(
            default_site=DEFAULT_SITE,
            today=today.isoformat(),
            weekday=today.strftime("%A"),
            catalog=_catalog_text(),
        )
        prompt = USER_TEMPLATE.format(
            previous=previous.model_dump_json() if previous else "null",
            pending=pending or "none",
            history=history or "(none)",
            text=text,
        )
        try:
            raw = await llm.generate_json(system, prompt)
            return _validate(raw), "llm"
        except (LLMError, ValidationError, json.JSONDecodeError, TypeError) as e:
            log.warning("LLM intent parsing failed, using heuristic: %s", e)
    return heuristic_parse(text, previous, today), "heuristic"
