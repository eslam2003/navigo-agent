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

from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.conversation import ConversationStore
from app.agent.graph import GraphDeps
from app.agent.prefs import RedisPrefsStore
from app.agent.requests import BookingLedger, RedisRequestStore
from app.agent.runner import BookingRunner
from app.bot.access import AccessMiddleware, AccessStore, RedisAccessStore
from app.bot.booking import BookingCoordinator
from app.bot.handlers import router
from app.bot.notifier import TelegramNotifier
from app.core import audit as audit_log
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.core.startup import enforce_startup
from app.workers.events import consume_events

log = logging.getLogger(__name__)

COMMANDS = {
    "ar": [("help", "إزاي تستخدم NaviGo"), ("status", "طلباتي"), ("cancel", "إلغاء الطلبات"),
           ("reset", "نبدأ من الأول"), ("lang", "اللغة"), ("mode", "طريقة التصفح"),
           ("deletemydata", "امسح بياناتي")],
    "en": [("help", "How to use NaviGo"), ("status", "My requests"), ("cancel", "Cancel requests"),
           ("reset", "Start over"), ("lang", "Language"), ("mode", "Browsing mode"),
           ("deletemydata", "Delete my data")],
}  # fmt: skip


def build_coordinator(bot: Bot) -> BookingCoordinator:
    s = get_settings()
    r = redis.Redis.from_url(s.redis_url.get_secret_value(), decode_responses=True)
    prefs = RedisPrefsStore(r)
    audit_log.configure(r)  # audit events also go to a capped Redis list
    # /mode (per user) > ADAPTER_MODE (default "playwright")
    registry = AdapterRegistry(
        SessionStore(), mode_for=lambda uid: prefs.get(uid).adapter_mode or s.adapter_mode
    )
    runner = BookingRunner(GraphDeps(registry, BookingLedger()))
    return BookingCoordinator(
        runner,
        registry,
        RedisRequestStore(r),
        ConversationStore(ttl_seconds=s.conversation_ttl_seconds),
        TelegramNotifier(bot),
        prefs=prefs,
    )


def build_dispatcher(coordinator: BookingCoordinator, access: AccessStore) -> Dispatcher:
    dp = Dispatcher()
    dp["coordinator"] = coordinator
    dp["access"] = access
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
    coordinator = build_coordinator(bot)
    events_redis = aioredis.Redis.from_url(
        settings.redis_url.get_secret_value(), decode_responses=True
    )
    consumer = asyncio.create_task(consume_events(events_redis, coordinator.handle_event))
    log.info(
        "starting polling as @%s (env=%s, monitor interval=%ss)",
        me.username,
        settings.app_env,
        settings.monitor_interval_seconds,
    )
    try:
        access = RedisAccessStore(
            redis.Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
        )
        if not access.admins():
            log.warning("ADMIN_USER_IDS is empty: nobody can approve new users")
        await build_dispatcher(coordinator, access).start_polling(bot)
    finally:
        consumer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await consumer
        await events_redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
