"""Natural-language request -> structured BookingIntent.

One LLM call per user message at most. If the LLM is unavailable (free-tier 429/503 storms), a
keyword heuristic keeps the bot usable for the common cases.
"""

import json
import logging
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.agent.catalog import DEFAULT_SITE, SITES
from app.agent.llm import LLMError, LLMProvider

log = logging.getLogger(__name__)

Action = Literal["book", "monitor", "status", "cancel", "help", "unknown"]


class BookingIntent(BaseModel):
    action: Action = "unknown"
    service: str | None = Field(None, description="catalog service code, or null")
    service_text: str | None = Field(None, description="the user's own words for the service")
    site: str = DEFAULT_SITE
    earliest: date | None = None
    latest: date | None = None
    time_of_day: Literal["any", "morning", "afternoon", "evening"] = "any"
    monitor_if_none: bool = False
    language: Literal["ar", "en"] = "en"
    clarification: str | None = Field(None, description="question to ask if the request is unclear")


SYSTEM_PROMPT = """You convert a user's booking request into JSON. You never book anything yourself.
Return ONLY a JSON object with these keys:
- action: one of "book" (find and book a slot), "monitor" (only watch for slots and notify),
  "status" (ask about their tasks/bookings), "cancel" (stop a task), "help", "unknown".
- service: the matching service code from the catalog below, or null if none matches.
- service_text: the user's own words for the service, or null.
- site: site key from the catalog (default "{default_site}").
- earliest, latest: ISO dates (YYYY-MM-DD) for the acceptable window, or null. Today is {today}.
  Resolve relative dates ("tomorrow", "next week", "بكرة", "الأسبوع الجاي").
- time_of_day: "any" | "morning" | "afternoon" | "evening".
- monitor_if_none: true if the user wants to be notified/monitoring when nothing is available
  (e.g. "if none, watch", "لو مفيش راقب وبلغني"). For action "monitor" set it true.
- language: "ar" if the user wrote Arabic, else "en".
- clarification: a short question in the user's language if the service is missing or ambiguous,
  else null.
Catalog:
{catalog}
"""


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
    if intent.action in ("book", "monitor") and not intent.service and not intent.clarification:
        intent.clarification = (
            "أي خدمة تحب أحجزلك فيها؟" if intent.language == "ar" else "Which service do you mean?"
        )
    return intent


_AR = re.compile(r"[؀-ۿ]")
_MONITOR = re.compile(r"(monitor|watch|notify|alert|راقب|بلغ|نبه|تابع|لو مفيش|لو ملقيتش)", re.I)
_BOOK = re.compile(r"(book|reserve|appointment|احجز|حجز|ميعاد|موعد)", re.I)
_STATUS = re.compile(r"(status|my tasks|my bookings|حالة|طلباتي|حجوزاتي)", re.I)
_CANCEL = re.compile(r"(cancel|stop|الغ|إلغ|وقف)", re.I)


def heuristic_parse(text: str) -> BookingIntent:
    """Keyword fallback used only when the LLM is unavailable."""
    lang = "ar" if _AR.search(text) else "en"
    low = text.lower()
    service = None
    for site in SITES.values():
        for s in site.services:
            if any(a.lower() in low for a in (*s.aliases, s.code, s.name)):
                service = s.code
                break
    monitor = bool(_MONITOR.search(text))
    if _STATUS.search(text):
        action = "status"
    elif _CANCEL.search(text):
        action = "cancel"
    elif _BOOK.search(text) or (service and not monitor):
        action = "book"
    elif monitor:
        action = "monitor"
    else:
        action = "unknown"
    return _validate(
        {"action": action, "service": service, "monitor_if_none": monitor, "language": lang}
    )


async def parse_intent(
    text: str, llm: LLMProvider | None, today: date | None = None
) -> tuple[BookingIntent, str]:
    """Returns (intent, source) where source is "llm" or "heuristic"."""
    today = today or date.today()
    if llm is not None:
        system = SYSTEM_PROMPT.format(
            default_site=DEFAULT_SITE, today=today.isoformat(), catalog=_catalog_text()
        )
        try:
            raw = await llm.generate_json(system, text)
            return _validate(raw), "llm"
        except (LLMError, ValidationError, json.JSONDecodeError, TypeError) as e:
            log.warning("LLM intent parsing failed, using heuristic: %s", e)
    return heuristic_parse(text), "heuristic"
