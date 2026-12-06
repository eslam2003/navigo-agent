"""aiogram implementation of the Notifier protocol used by BookingCoordinator."""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.booking import Buttons

log = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, bot: Bot):
        self.bot = bot

    @staticmethod
    def _markup(buttons: Buttons | None) -> InlineKeyboardMarkup | None:
        if not buttons:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
                for row in buttons
            ]
        )

    async def send(self, chat_id: int, text: str, buttons: Buttons | None = None) -> int:
        msg = await self.bot.send_message(chat_id, text, reply_markup=self._markup(buttons))
        return msg.message_id

    async def send_photo(self, chat_id: int, photo: bytes, caption: str) -> int:
        msg = await self.bot.send_photo(
            chat_id, BufferedInputFile(photo, "captcha.png"), caption=caption
        )
        return msg.message_id

    async def delete(self, chat_id: int, message_id: int) -> bool:
        try:
            return bool(await self.bot.delete_message(chat_id, message_id))
        except TelegramAPIError as e:
            log.warning("could not delete message %s: %s", message_id, type(e).__name__)
            return False

    async def chat_action(self, chat_id: int, action: str = "typing") -> None:
        # Best-effort "typing…" indicator; it expires after ~5s, so callers re-send it.
        try:
            await self.bot.send_chat_action(chat_id, action)
        except TelegramAPIError as e:
            log.debug("chat_action failed: %s", type(e).__name__)
