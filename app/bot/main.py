"""Bot entrypoint (long polling). Run: uv run python -m app.bot.main

Needs the mock site running: uv run uvicorn mock_site.main:app --port 8001
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BotCommandScopeDefault

from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.conversation import ConversationStore
from app.agent.graph import GraphDeps
from app.agent.requests import BookingLedger, RequestStore
from app.agent.runner import BookingRunner
from app.bot.booking import BookingCoordinator
from app.bot.handlers import router
from app.bot.notifier import TelegramNotifier
from app.core.config import get_settings
from app.core.logging import setup_logging

log = logging.getLogger(__name__)

COMMANDS = {
    "ar": [("help", "إزاي تستخدم NaviGo"), ("status", "طلباتي"), ("cancel", "إلغاء الطلبات"),
           ("reset", "نبدأ من الأول")],
    "en": [("help", "How to use NaviGo"), ("status", "My requests"), ("cancel", "Cancel requests"),
           ("reset", "Start over")],
}  # fmt: skip


def build_coordinator(bot: Bot) -> BookingCoordinator:
    registry = AdapterRegistry(SessionStore())
    runner = BookingRunner(GraphDeps(registry, BookingLedger()))
    return BookingCoordinator(
        runner, registry, RequestStore(), ConversationStore(), TelegramNotifier(bot)
    )


def build_dispatcher(coordinator: BookingCoordinator) -> Dispatcher:
    dp = Dispatcher()
    dp["coordinator"] = coordinator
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
    settings = get_settings()
    bot = Bot(settings.telegram_bot_token.get_secret_value())
    await set_commands(bot)
    me = await bot.get_me()
    log.info("starting polling as @%s", me.username)
    await build_dispatcher(build_coordinator(bot)).start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
