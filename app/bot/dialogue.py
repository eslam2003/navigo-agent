"""Dialogue manager: one user message in -> reply texts out. Telegram-agnostic and unit-tested.

- Yes/no answers to the bot's own questions are handled WITHOUT an LLM call.
- At most one LLM call per message (intent extraction with short context).
- Exactly one focused follow-up question when information is missing.
"""

import re
from datetime import date

from app.agent.conversation import ConversationContext, classify_reply
from app.agent.intent import BookingIntent, parse_intent
from app.agent.llm import LLMProvider
from app.bot.texts import service_text, services_list, summary, t

_AR = re.compile(r"[؀-ۿ]")


def _lang(text: str, ctx: ConversationContext) -> str:
    if _AR.search(text):
        return "ar"
    if re.search(r"[A-Za-z]{2,}", text):
        return "en"
    return ctx.intent.language if ctx.intent else "ar"


def _next_step(intent: BookingIntent, ctx: ConversationContext) -> list[str]:
    lang = intent.language
    parts = [t(lang, "next_step")]
    if intent.monitor_if_none:
        parts.append(t(lang, "monitor_noted"))
        ctx.pending = None
    else:
        parts.append(t(lang, "offer_monitor"))
        ctx.pending = "offer_monitor"
    return ["\n\n".join(parts)]


def _plan_booking(intent: BookingIntent, ctx: ConversationContext) -> list[str]:
    """Ask one missing thing, or summarise and ask for confirmation."""
    lang = intent.language
    if not intent.service:
        ctx.pending = "service"
        return [t(lang, "ask_service", services=services_list(lang))]
    if not intent.has_date_preference:
        ctx.pending = "date"
        return [t(lang, "ask_date", service=service_text(intent))]
    ctx.pending = "confirm"
    return [f"{t(lang, 'summary_head')}\n{summary(intent)}\n\n{t(lang, 'confirm_q')}"]


async def respond(
    ctx: ConversationContext, text: str, llm: LLMProvider | None, today: date | None = None
) -> list[str]:
    history = ctx.history_text()
    ctx.add("user", text)
    replies = await _respond(ctx, text, llm, today, history)
    for r in replies:
        ctx.add("bot", r)
    return replies


async def _respond(ctx, text, llm, today, history) -> list[str]:
    lang = _lang(text, ctx)
    intent = ctx.intent

    # ---- confirmations: no LLM call
    if intent is not None and ctx.pending in ("confirm", "offer_monitor"):
        yn = classify_reply(text)
        if yn is not None:
            intent.language = lang
            if ctx.pending == "confirm" and yn == "yes":
                return _next_step(intent, ctx)
            if ctx.pending == "confirm" and yn == "no":
                ctx.pending = None
                return [t(lang, "what_to_change")]
            ctx.pending = None
            if yn == "yes":
                intent.monitor_if_none = True
                return [t(lang, "monitor_saved")]
            return [t(lang, "no_monitor")]

    # ---- one LLM call with context
    new, source = await parse_intent(
        text, llm, today, previous=intent, pending=ctx.pending, history=history
    )
    new.language = lang
    note = [t(lang, "heuristic_note")] if source == "heuristic" else []

    if new.action == "help":
        ctx.pending = None
        return [t(lang, "help", services=services_list(lang))]
    if new.action == "status":
        return [
            t(lang, "status_pending", summary=summary(intent))
            if intent
            else t(lang, "status_empty")
        ]
    if new.action == "cancel":
        ctx.intent, ctx.pending = None, None
        return [t(lang, "cancelled")]
    if new.action == "ask_availability":
        if intent is None and not new.service:
            ctx.intent, ctx.pending = new.model_copy(update={"action": "book"}), "service"
            return [t(lang, "ask_service", services=services_list(lang))]
        merged = new.model_copy(update={"action": (intent.action if intent else "book")})
        ctx.intent = merged
        msg = t(lang, "availability_not_yet")
        if merged.monitor_if_none:
            ctx.pending = None
            return [msg + "\n" + t(lang, "monitor_noted")]
        ctx.pending = "offer_monitor"
        return [msg + "\n\n" + t(lang, "offer_monitor")]
    if new.action in ("book", "monitor"):
        ctx.intent = new
        replies = _plan_booking(new, ctx)
        return [replies[0] + ("\n\n" + note[0] if note else "")]

    # unknown: if we're mid-conversation, re-ask the pending question instead of giving up
    if intent is not None and ctx.pending in ("service", "date", "confirm"):
        return _plan_booking(intent, ctx)
    return [t(lang, "unknown")]
