"""Telegram handlers: ordering, language, typing/progress, then dialogue or the booking flow.

Routing order for a text message (per-user lock keeps replies in order):
1. A login is in progress -> the text goes ONLY to BookingCoordinator (it may be a password; it
   never reaches the dialogue, the LLM, history, or logs).
2. Otherwise -> dialogue manager; its `effect` is then carried out by the coordinator.
"""

import asyncio
import contextlib
import logging
from collections import defaultdict

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from app.agent.llm import get_llm
from app.bot.booking import BookingCoordinator
from app.bot.dialogue import detect_language, respond
from app.bot.texts import services_list, t

log = logging.getLogger(__name__)
router = Router(name="main")

_user_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_user_langs: dict[int, str] = {}
PROGRESS_AFTER_SECONDS = 3.0


def user_lang(message: Message | CallbackQuery, text: str | None = None) -> str:
    """First contact: Telegram language_code. Afterwards: the language the user writes in."""
    user = message.from_user
    uid = user.id if user else 0
    if uid not in _user_langs:
        code = (user.language_code or "") if user else ""
        _user_langs[uid] = "ar" if code.startswith("ar") or not code else "en"
    if text and not text.startswith("/"):
        _user_langs[uid] = detect_language(text, _user_langs[uid])
    return _user_langs[uid]


async def run_with_progress(
    bot: Bot, chat_id: int, lang: str, work, progress: bool = True
) -> tuple[object, int | None]:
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
        if progress:
            done, _ = await asyncio.wait({task}, timeout=PROGRESS_AFTER_SECONDS)
            if not done:
                msg = await bot.send_message(chat_id, t(lang, "processing"))
                progress_id = msg.message_id
        result = await task
    finally:
        typing.cancel()
    return result, progress_id


# ---------------------------------------------------------------------- commands


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    lang = user_lang(message)
    await message.answer(t(lang, "help", services=services_list(lang)))


@router.message(Command("status"))
async def cmd_status(message: Message, coordinator: BookingCoordinator) -> None:
    await message.answer(coordinator.status_text(message.from_user.id, user_lang(message)))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, coordinator: BookingCoordinator) -> None:
    uid, lang = message.from_user.id, user_lang(message)
    async with _user_locks[uid]:
        n = await coordinator.cancel_all(uid)
        ctx = coordinator.conversations.get(uid)
        ctx.intent, ctx.pending, ctx.finalized = None, None, False
    await message.answer(t(lang, "cancelled" if n else "nothing_to_cancel"))


@router.message(Command("reset"))
async def cmd_reset(message: Message, coordinator: BookingCoordinator) -> None:
    coordinator.conversations.reset(message.from_user.id)
    await message.answer(t(user_lang(message), "reset"))


# ---------------------------------------------------------------------- text


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, bot: Bot, coordinator: BookingCoordinator) -> None:
    uid, chat_id = message.from_user.id, message.chat.id
    # One lock per user: replies stay in the same order as the user's messages.
    async with _user_locks[uid]:
        if coordinator.has_login(uid):
            # Possibly a password: never detect language from it, never log or store it.
            await coordinator.handle_login_input(uid, chat_id, message.message_id, message.text)
            return

        lang = user_lang(message, message.text)
        ctx = coordinator.conversations.get(uid)
        replies, progress_id = await run_with_progress(
            bot, chat_id, lang, respond(ctx, message.text, get_llm(), default_lang=lang)
        )
        coordinator.conversations.touch(uid)
        effect, ctx.effect = ctx.effect, None
        if effect == "start_booking" and coordinator.is_duplicate(uid, ctx.intent):
            replies = []  # the coordinator will say it's already in progress
        log.info("user=%s pending=%s effect=%s", uid, ctx.pending, effect)

        for i, text in enumerate(replies):
            if i == 0 and progress_id is not None:
                with contextlib.suppress(Exception):
                    await bot.edit_message_text(text, chat_id=chat_id, message_id=progress_id)
                    progress_id = None
                    continue
            await message.answer(text)
        if progress_id is not None:  # no reply text: remove the progress message
            with contextlib.suppress(Exception):
                await bot.delete_message(chat_id, progress_id)

        if effect == "start_booking":
            await run_with_progress(
                bot,
                chat_id,
                lang,
                coordinator.start_request(
                    uid, chat_id, ctx.intent, message.from_user.full_name, lang
                ),
                progress=False,
            )
        elif effect == "monitor_request":
            await coordinator.mark_monitoring(uid)
        elif effect == "status":
            await message.answer(coordinator.status_text(uid, lang))
        elif effect == "cancel":
            n = await coordinator.cancel_all(uid)
            await message.answer(t(lang, "cancelled" if n else "nothing_to_cancel"))


# ---------------------------------------------------------------------- buttons


@router.callback_query(F.data.startswith("bk:"))
async def on_button(cb: CallbackQuery, bot: Bot, coordinator: BookingCoordinator) -> None:
    uid, lang = cb.from_user.id, user_lang(cb)
    chat_id = cb.message.chat.id if cb.message else uid
    async with _user_locks[uid]:
        if not await coordinator.button_is_current(uid, cb.data):
            await cb.answer(t(lang, "btn_expired"), show_alert=False)
            return
        await cb.answer("⏳")
        if cb.message:  # remove the buttons so they can't be pressed twice
            with contextlib.suppress(Exception):
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=cb.message.message_id, reply_markup=None
                )
        await run_with_progress(
            bot, chat_id, lang, coordinator.on_button(uid, chat_id, cb.data, lang), progress=False
        )
