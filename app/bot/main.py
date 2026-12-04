"""Bot entrypoint (long polling). Run: uv run python -m app.bot.main

Needs: mock site (uvicorn mock_site.main:app --port 8001), Redis, and for monitoring the Celery
worker + beat (see README).
"""

import asyncio
import contextlib
import logging

import redis
import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BotCommandScopeDefault
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.conversation import ConversationStore
from app.agent.graph import GraphDeps
from app.agent.prefs import RedisPrefsStore
from app.agent.reminders import RedisReminderStore
from app.agent.requests import BookingLedger, Ledger, RedisRequestStore
from app.agent.runner import BookingRunner
from app.bot.access import AccessMiddleware, AccessStore, RedisAccessStore
from app.bot.booking import BookingCoordinator
from app.bot.flight import FlightAssistant
from app.bot.handlers import router
from app.bot.notifier import TelegramNotifier
from app.bot.rawdah import RawdahAssistant
from app.core import audit as audit_log
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.core.startup import enforce_startup
from app.workers.events import consume_events

log = logging.getLogger(__name__)

COMMANDS = {
    "ar": [("help", "إزاي تستخدم NaviGo"), ("status", "طلباتي"), ("flight", "ابحث عن رحلات طيران"),
           ("cancel", "إلغاء الطلبات"),
           ("rawdah", "مساعد حجز الروضة"), ("myrawdah", "تذكيرات الروضة"),
           ("reset", "نبدأ من الأول"), ("lang", "اللغة"), ("mode", "طريقة التصفح"),
           ("deletemydata", "امسح بياناتي")],
    "en": [("help", "How to use NaviGo"), ("status", "My requests"), ("flight", "Search flights"),
           ("cancel", "Cancel requests"),
           ("rawdah", "Rawdah booking helper"), ("myrawdah", "Rawdah reminders"),
           ("reset", "Start over"), ("lang", "Language"), ("mode", "Browsing mode"),
           ("deletemydata", "Delete my data")],
}  # fmt: skip


def build_coordinator(
    bot: Bot, ledger: Ledger | None = None, checkpointer: BaseCheckpointSaver | None = None
) -> BookingCoordinator:
    """Defaults are in-memory (PERSISTENCE=memory); main() passes the Postgres ones."""
    s = get_settings()
    r = redis.Redis.from_url(s.redis_url.get_secret_value(), decode_responses=True)
    prefs = RedisPrefsStore(r)
    audit_log.configure(r)  # audit events also go to a capped Redis list
    # /mode (per user) > ADAPTER_MODE (default "playwright")
    registry = AdapterRegistry(
        SessionStore(), mode_for=lambda uid: prefs.get(uid).adapter_mode or s.adapter_mode
    )
    runner = BookingRunner(GraphDeps(registry, ledger or BookingLedger()), checkpointer)
    return BookingCoordinator(
        runner,
        registry,
        RedisRequestStore(r),
        ConversationStore(ttl_seconds=s.conversation_ttl_seconds),
        TelegramNotifier(bot),
        prefs=prefs,
    )


def build_dispatcher(
    coordinator: BookingCoordinator,
    access: AccessStore,
    rawdah: RawdahAssistant,
    flight: FlightAssistant,
) -> Dispatcher:
    dp = Dispatcher()
    dp["coordinator"] = coordinator
    dp["access"] = access
    dp["rawdah"] = rawdah
    dp["flight"] = flight
    # Before ANY handler: allowlist, per-user rate limit, input length (security part 2).
    guard = AccessMiddleware(access)
    dp.message.outer_middleware(guard)
    dp.callback_query.outer_middleware(guard)
    dp.include_router(router)
    return dp


async def set_commands(bot: Bot) -> None:
    for lang, cmds in COMMANDS.items():
        await bot.set_my_commands(
            [BotCommand(command=c, description=d) for c, d in cmds],
            scope=BotCommandScopeDefault(),
            language_code=None if lang == "en" else lang,
        )


async def main() -> None:
    setup_logging()
    enforce_startup("bot")  # refuses APP_ENV=production with leaked secrets
    settings = get_settings()
    bot = Bot(settings.telegram_bot_token.get_secret_value())
    await set_commands(bot)
    me = await bot.get_me()
    async with contextlib.AsyncExitStack() as stack:
        await run_bot(bot, me.username, stack)


async def run_bot(bot: Bot, username: str | None, stack: contextlib.AsyncExitStack) -> None:
    settings = get_settings()
    events_redis = aioredis.Redis.from_url(
        settings.redis_url.get_secret_value(), decode_responses=True
    )
    stack.push_async_callback(events_redis.aclose)
    background: list[asyncio.Task] = []
    if settings.persistence == "postgres":
        # Phase 7: checkpoints, ledger and audit trail in Postgres (app role, DML only).
        from app.db import app_engine
        from app.db.audit_sink import run_audit_sink
        from app.db.checkpoint import open_checkpointer
        from app.db.ledger import PgBookingLedger

        engine = app_engine()
        stack.push_async_callback(engine.dispose)
        checkpointer = await stack.enter_async_context(
            open_checkpointer(settings.database_url.get_secret_value())
        )
        ledger = PgBookingLedger(engine, settings.ledger_claim_ttl_seconds)
        coordinator = build_coordinator(bot, ledger, checkpointer)
        background.append(
            asyncio.create_task(run_audit_sink(events_redis, engine, settings.audit_retention_days))
        )
    else:
        log.warning("PERSISTENCE=memory: pending confirmations are lost on restart")
        coordinator = build_coordinator(bot)

    # Rawdah reminder assistant (never contacts Nusuk). Its store is Redis-shared with the worker,
    # which fires due reminders onto navigo:events.
    rem_redis = redis.Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
    rawdah = RawdahAssistant(RedisReminderStore(rem_redis), coordinator.notifier)
    # Flight search (Duffel TEST mode, search + display only; no booking).
    flight = FlightAssistant(coordinator.notifier)

    async def dispatch_event(event: dict) -> None:
        if event.get("type") == "reminder_due":
            async with coordinator.user_lock(int(event.get("user_id") or 0)):
                await rawdah.deliver(event)
        else:
            await coordinator.handle_event(event)

    background.append(asyncio.create_task(consume_events(events_redis, dispatch_event)))
    log.info(
        "starting polling as @%s (env=%s, persistence=%s, monitor interval=%ss)",
        username,
        settings.app_env,
        settings.persistence,
        settings.monitor_interval_seconds,
    )
    try:
        access = RedisAccessStore(
            redis.Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
        )
        if not access.admins():
            log.warning("ADMIN_USER_IDS is empty: nobody can approve new users")
        await build_dispatcher(coordinator, access, rawdah, flight).start_polling(bot)
    finally:
        for task in background:
            task.cancel()
        for task in background:
            with contextlib.suppress(asyncio.CancelledError):
                await task


if __name__ == "__main__":
    asyncio.run(main())
