"""Telegram handlers: ordering, typing indicator, progress message, then the dialogue manager."""

import asyncio
import contextlib
import logging
import re
from collections import defaultdict

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from app.agent.conversation import ConversationStore
from app.agent.llm import get_llm
from app.bot.dialogue import respond
from app.bot.texts import services_list, summary, t

log = logging.getLogger(__name__)
router = Router(name="main")

conversations = ConversationStore()
_user_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
PROGRESS_AFTER_SECONDS = 3.0


def _lang(message: Message) -> str:
    if message.text and re.search(r"[؀-ۿ]", message.text):
        return "ar"
    code = (message.from_user.language_code or "") if message.from_user else ""
    return "en" if code.startswith("en") else "ar"


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    lang = _lang(message)
    await message.answer(t(lang, "help", services=services_list(lang)))


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    lang = _lang(message)
    ctx = conversations.get(message.from_user.id)
    if ctx.intent:
        await message.answer(t(lang, "status_pending", summary=summary(ctx.intent)))
    else:
        await message.answer(t(lang, "status_empty"))


@router.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    conversations.reset(message.from_user.id)
    await message.answer(t(_lang(message), "reset"))


async def run_with_progress(
    bot: Bot, chat_id: int, lang: str, work
) -> tuple[list[str], int | None]:
    """Show typing immediately; post a progress message if work takes > PROGRESS_AFTER_SECONDS."""
    progress_id = None
    task = asyncio.ensure_future(work)

    async def keep_typing():
        # Telegram shows "typing" for ~5s per call; refresh until the work is done.
        while not task.done():
            with contextlib.suppress(Exception):
                await bot.send_chat_action(chat_id, "typing")
            await asyncio.sleep(4.0)

    typing = asyncio.create_task(keep_typing())
    try:
        done, _ = await asyncio.wait({task}, timeout=PROGRESS_AFTER_SECONDS)
        if not done:
            msg = await bot.send_message(chat_id, t(lang, "processing"))
            progress_id = msg.message_id
        replies = await task
    finally:
        typing.cancel()
    return replies, progress_id


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, bot: Bot) -> None:
    user_id = message.from_user.id
    # One lock per user: replies stay in the same order as the user's messages.
    async with _user_locks[user_id]:
        ctx = conversations.get(user_id)
        lang = _lang(message)
        replies, progress_id = await run_with_progress(
            bot, message.chat.id, lang, respond(ctx, message.text, get_llm())
        )
        conversations.touch(user_id)
        log.info(
            "user=%s pending=%s action=%s", user_id, ctx.pending, ctx.intent and ctx.intent.action
        )
        for i, text in enumerate(replies):
            if i == 0 and progress_id is not None:
                with contextlib.suppress(Exception):
                    await bot.edit_message_text(
                        text, chat_id=message.chat.id, message_id=progress_id
                    )
                    continue
            await message.answer(text)
