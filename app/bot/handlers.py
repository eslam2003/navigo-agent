"""Telegram handlers. Phase 2: commands + intent parsing echo. Booking flow is wired in Phase 4."""

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from app.agent.catalog import SITES, find_service
from app.agent.intent import BookingIntent, parse_intent
from app.agent.llm import get_llm

log = logging.getLogger(__name__)
router = Router(name="main")

HELP_AR = (
    "أهلاً! أنا NaviGo 👋\n"
    "قولّي عايز تحجز إيه بكلامك العادي، مثلاً:\n"
    "• «احجزلي أقرب ميعاد تجديد جواز السفر، ولو مفيش راقب وبلغني»\n"
    "• «I need a dental check-up next week, mornings only»\n\n"
    "مش هحجز أو أدفع أي حاجة غير لما تدوس «تأكيد» بنفسك.\n"
    "الأوامر: /help /status"
)


def services_list() -> str:
    return "\n".join(f"• {s.name}" for site in SITES.values() for s in site.services)


def describe(intent: BookingIntent) -> str:
    ar = intent.language == "ar"
    svc = find_service(intent.service, intent.site)
    labels = {
        "book": ("حجز", "Book"),
        "monitor": ("مراقبة", "Monitor"),
        "status": ("حالة الطلبات", "Status"),
        "cancel": ("إلغاء", "Cancel"),
        "help": ("مساعدة", "Help"),
        "unknown": ("مش واضح", "Unclear"),
    }
    lines = [
        ("الطلب: " if ar else "Request: ") + labels[intent.action][0 if ar else 1],
        ("الخدمة: " if ar else "Service: ") + (svc.name if svc else (intent.service_text or "—")),
    ]
    if intent.earliest or intent.latest:
        lines.append(
            ("الفترة: " if ar else "Window: ")
            + f"{intent.earliest or '…'} → {intent.latest or '…'}"
        )
    if intent.time_of_day != "any":
        lines.append(("الوقت: " if ar else "Time: ") + intent.time_of_day)
    if intent.monitor_if_none:
        lines.append(
            "لو مفيش مواعيد هراقب وأبلغك." if ar else "If nothing is free I'll monitor and notify."
        )
    return "\n".join(lines)


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_AR + "\n\nالخدمات المتاحة:\n" + services_list())


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    await message.answer("مفيش طلبات شغالة دلوقتي.")


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message) -> None:
    await message.bot.send_chat_action(message.chat.id, "typing")
    intent, source = await parse_intent(message.text, get_llm())
    log.info("intent parsed via %s: action=%s service=%s", source, intent.action, intent.service)
    if intent.action == "help":
        await cmd_help(message)
        return
    text = describe(intent)
    if intent.clarification:
        text += "\n\n❓ " + intent.clarification
    if source == "heuristic":
        text += "\n\n(ملاحظة: الذكاء الاصطناعي مشغول دلوقتي، ففهمت طلبك بطريقة مبسطة.)"
    await message.answer(text)
