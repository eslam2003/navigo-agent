"""Dialogue manager: one user message in -> reply texts out. Telegram-agnostic and unit-tested.

- Yes/no answers to the bot's own questions are handled WITHOUT an LLM call.
- At most one LLM call per message (intent extraction with short context).
- Exactly one focused follow-up question when information is missing.
- After a request is finalized, acknowledgements ("تمام", "شكراً", "ok") get a short closing
  reply; the request is only re-opened when the user actually asks for a change.
- Side effects (start booking, monitoring, status, cancel) are signalled via `ctx.effect` and
  carried out by the bot layer (BookingCoordinator), which owns idempotency.
"""

import re
from datetime import date

from app.agent.conversation import ConversationContext, classify_reply, is_acknowledgement
from app.agent.intent import BookingIntent, parse_intent
from app.agent.llm import LLMProvider
from app.agent.requests import request_key
from app.bot.texts import service_text, services_list, summary, t

_AR = re.compile(r"[؀-ۿ]")


def detect_language(text: str, fallback: str) -> str:
    if _AR.search(text):
        return "ar"
    if re.search(r"[A-Za-z]{2,}", text):
        return "en"
    return fallback


def _plan_booking(intent: BookingIntent, ctx: ConversationContext) -> list[str]:
    """Ask one missing thing, or summarise and ask for confirmation."""
    lang = intent.language
    ctx.finalized = False
    if not intent.service:
        ctx.pending = "service"
        return [t(lang, "ask_service", services=services_list(lang))]
    if not intent.has_date_preference:
        ctx.pending = "date"
        return [t(lang, "ask_date", service=service_text(intent))]
    ctx.pending = "confirm"
    return [f"{t(lang, 'summary_head')}\n{summary(intent)}\n\n{t(lang, 'confirm_q')}"]


def _same_request(a: BookingIntent | None, b: BookingIntent) -> bool:
    return a is not None and request_key(0, a) == request_key(0, b)


async def respond(
    ctx: ConversationContext,
    text: str,
    llm: LLMProvider | None,
    today: date | None = None,
    default_lang: str = "ar",
    force_lang: str | None = None,
) -> list[str]:
    """`force_lang`: the user picked a language with /lang; it wins over detection."""
    history = ctx.history_text()
    ctx.add("user", text)
    ctx.effect = None
    lang = force_lang or detect_language(text, ctx.intent.language if ctx.intent else default_lang)
    replies = await _respond(ctx, text, llm, today, history, lang)
    for r in replies:
        ctx.add("bot", r)
    return replies


async def _respond(ctx, text, llm, today, history, lang) -> list[str]:
    intent: BookingIntent | None = ctx.intent

    # ---- answers to the bot's own yes/no questions: no LLM call
    if intent is not None and ctx.pending in ("confirm", "offer_monitor"):
        yn = classify_reply(text)
        if yn is not None:
            intent.language = lang
            if ctx.pending == "confirm":
                if yn == "no":
                    ctx.pending = None
                    return [t(lang, "what_to_change")]
                ctx.pending, ctx.finalized, ctx.effect = None, True, "start_booking"
                return [t(lang, "starting")]
            ctx.pending = None
            if yn == "yes":
                intent.monitor_if_none = True
                ctx.effect = "monitor_request"
                return [t(lang, "monitor_saved")]
            return [t(lang, "no_monitor")]

    # ---- closing remarks after the request was handed off: no LLM call
    if ctx.finalized and ctx.pending is None and is_acknowledgement(text):
        return [t(lang, "closing")]

    # ---- one LLM call with context
    new, source = await parse_intent(
        text, llm, today, previous=intent, pending=ctx.pending, history=history
    )
    new.language = lang
    note = "\n\n" + t(lang, "heuristic_note") if source == "heuristic" else ""

    if new.action == "help":
        ctx.pending = None
        return [t(lang, "help", services=services_list(lang))]
    if new.action == "status":
        ctx.effect = "status"
        return []
    if new.action == "cancel":
        ctx.intent, ctx.pending, ctx.finalized = None, None, False
        ctx.effect = "cancel"
        return []
    if new.action in ("book", "monitor", "ask_availability"):
        if new.action == "ask_availability":
            new = new.model_copy(update={"action": intent.action if intent else "book"})
        if ctx.finalized and _same_request(intent, new):
            # e.g. "امتى؟" or a repeat of the same request: it's already being worked on
            ctx.effect = "status"
            return []
        ctx.intent = new
        return [_plan_booking(new, ctx)[0] + note]

    # unknown: if we're mid-conversation, re-ask the pending question instead of giving up
    if intent is not None and ctx.pending in ("service", "date", "confirm"):
        return _plan_booking(intent, ctx)
    if ctx.finalized:
        return [t(lang, "closing")]
    return [t(lang, "unknown")]
