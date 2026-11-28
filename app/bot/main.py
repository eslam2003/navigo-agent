"""Bot entrypoint (long polling). Run: uv run python -m app.bot.main"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from app.bot.handlers import router
from app.core.config import get_settings
from app.core.logging import setup_logging

log = logging.getLogger(__name__)


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(router)
    return dp


async def main() -> None:
    setup_logging()
    settings = get_settings()
    bot = Bot(settings.telegram_bot_token.get_secret_value())
    await bot.set_my_commands(
        [
            BotCommand(command="help", description="How to use NaviGo"),
            BotCommand(command="status", description="My tasks and bookings"),
        ]
    )
    me = await bot.get_me()
    log.info("starting polling as @%s", me.username)
    await build_dispatcher().start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
