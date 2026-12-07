"""Telegram handlers: ordering, language, typing/progress, then dialogue or the booking flow.

Routing order for a text message (per-user lock keeps replies in order):
1. A login is in progress -> the text goes ONLY to BookingCoordinator (it may be a password; it
   never reaches the dialogue, the LLM, history, or logs).
2. Otherwise -> dialogue manager; its `effect` is then carried out by the coordinator.
"""

import asyncio
import contextlib
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.agent.llm import get_llm
from app.agent.prefs import resolve_language
from app.bot.access import AccessStore, clean_text
from app.bot.booking import BookingCoordinator, Buttons
from app.bot.dialogue import respond
from app.bot.flight import FlightAssistant, is_flight
from app.bot.rawdah import RawdahAssistant, has_personal_data, is_rawdah, parse_cancel
from app.bot.restaurants import RestaurantAssistant
from app.bot.texts import services_list, t
from app.core.audit import audit
from app.core.config import get_settings

LANG_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="العربي", callback_data="lang:ar"),
            InlineKeyboardButton(text="English", callback_data="lang:en"),
        ],
        [InlineKeyboardButton(text="تلقائي / Auto", callback_data="lang:auto")],
    ]
)

log = logging.getLogger(__name__)
router = Router(name="main")

PROGRESS_AFTER_SECONDS = 3.0

# The /start menu. Each button carries "menu:<action>"; on_menu_button routes it to the flow.
# Order matches the services the user sees; mock appointments are clearly marked "تجريبي".
_MENU_ACTIONS = ("flight", "restaurants", "rawdah", "mock", "requests", "settings", "help")


def welcome_keyboard(lang: str) -> Buttons:
    return [
        [(t(lang, "btn_menu_flight"), "menu:flight"),
         (t(lang, "btn_menu_restaurants"), "menu:restaurants")],
        [(t(lang, "btn_menu_rawdah"), "menu:rawdah"),
         (t(lang, "btn_menu_mock"), "menu:mock")],
        [(t(lang, "btn_menu_requests"), "menu:requests"),
         (t(lang, "btn_menu_settings"), "menu:settings")],
        [(t(lang, "btn_menu_help"), "menu:help")],
    ]  # fmt: skip


def user_lang(
    message: Message | CallbackQuery, coordinator: BookingCoordinator, text: str | None = None
) -> str:
    """Manual /lang choice > language just written > language last written (persisted in Redis,
    survives restarts) > Telegram language_code on first contact."""
    user = message.from_user
    return resolve_language(
        coordinator.prefs, user.id if user else 0, user.language_code if user else None, text
    )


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


def _clear_flows(uid: int, flight: FlightAssistant, restaurants: RestaurantAssistant) -> None:
    """Drop every in-progress flow (flight wizard, restaurant search). Rawdah is stateless, and
    saved reminders live in the store, so neither is touched here."""
    flight.reset_flow(uid)
    restaurants.reset_flow(uid)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    coordinator: BookingCoordinator,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    """Professional welcome + inline service menu, and ONLY that. All prior flow state is cleared so
    no stale prompt or search leaks in after the welcome. Typing still works as a shortcut."""
    uid = message.from_user.id
    lang = user_lang(message, coordinator)
    _clear_flows(uid, flight, restaurants)
    coordinator.conversations.reset(uid)
    await coordinator.notifier.send(message.chat.id, t(lang, "welcome"), welcome_keyboard(lang))


@router.message(Command("help"))
async def cmd_help(message: Message, coordinator: BookingCoordinator) -> None:
    lang = user_lang(message, coordinator)
    await message.answer(t(lang, "help", services=services_list(lang)))


@router.message(Command("status"))
async def cmd_status(message: Message, coordinator: BookingCoordinator) -> None:
    lang = user_lang(message, coordinator)
    await message.answer(coordinator.status_text(message.from_user.id, lang))


@router.message(Command("rawdah"))
async def cmd_rawdah(
    message: Message, coordinator: BookingCoordinator, rawdah: RawdahAssistant
) -> None:
    uid, chat_id = message.from_user.id, message.chat.id
    arg = (message.text or "").split(maxsplit=1)[1:]
    async with coordinator.user_lock(uid):
        lang = user_lang(message, coordinator, arg[0] if arg else None)
        if arg and arg[0].strip():
            await rawdah.handle_text(uid, chat_id, lang, clean_text(arg[0]))
        else:
            await rawdah.show_info(chat_id, lang)


@router.message(Command("myrawdah"))
async def cmd_myrawdah(
    message: Message, coordinator: BookingCoordinator, rawdah: RawdahAssistant
) -> None:
    uid = message.from_user.id
    async with coordinator.user_lock(uid):
        await rawdah.list_reminders(uid, message.chat.id, user_lang(message, coordinator))


@router.callback_query(F.data.startswith("rem:cancel:"))
async def on_rawdah_cancel(
    cb: CallbackQuery, coordinator: BookingCoordinator, rawdah: RawdahAssistant
) -> None:
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    chat_id = cb.message.chat.id if cb.message else uid
    rid = parse_cancel(cb.data)
    await cb.answer()
    if rid is not None:
        async with coordinator.user_lock(uid):
            await rawdah.cancel(uid, chat_id, lang, rid)


@router.message(Command("flight"))
async def cmd_flight(
    message: Message, coordinator: BookingCoordinator, flight: FlightAssistant
) -> None:
    uid, chat_id = message.from_user.id, message.chat.id
    arg = (message.text or "").split(maxsplit=1)[1:]
    async with coordinator.user_lock(uid):
        lang = user_lang(message, coordinator, arg[0] if arg else None)
        await flight.start(uid, chat_id, lang, clean_text(arg[0]) if arg else "")


@router.callback_query(F.data.startswith("fl:"))
async def on_flight_button(
    cb: CallbackQuery, bot: Bot, coordinator: BookingCoordinator, flight: FlightAssistant
) -> None:
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    chat_id = cb.message.chat.id if cb.message else uid
    await cb.answer()
    # Remove the pressed keyboard so a step can't be answered twice — EXCEPT the offers message's
    # per-offer [book] buttons, so the user can still pick a different offer after viewing one.
    if cb.message and not cb.data.startswith("fl:book:"):
        with contextlib.suppress(Exception):
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=cb.message.message_id, reply_markup=None
            )
    async with coordinator.user_lock(uid):
        await flight.handle_callback(uid, chat_id, lang, cb.data)


@router.message(Command("restaurants"))
async def cmd_restaurants(
    message: Message, coordinator: BookingCoordinator, restaurants: RestaurantAssistant
) -> None:
    uid, chat_id = message.from_user.id, message.chat.id
    arg = (message.text or "").split(maxsplit=1)[1:]
    async with coordinator.user_lock(uid):
        lang = user_lang(message, coordinator, arg[0] if arg else None)
        if arg and arg[0].strip():
            await restaurants.start(uid, chat_id, lang, clean_text(arg[0]))
        else:
            await restaurants.show_prompt(chat_id, lang)


@router.callback_query(F.data.startswith("rst:"))
async def on_restaurant_button(
    cb: CallbackQuery, bot: Bot, coordinator: BookingCoordinator, restaurants: RestaurantAssistant
) -> None:
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    chat_id = cb.message.chat.id if cb.message else uid
    await cb.answer()
    async with coordinator.user_lock(uid):
        await restaurants.handle_callback(uid, chat_id, lang, cb.data)


@router.message(F.location)
async def on_location(
    message: Message, coordinator: BookingCoordinator, restaurants: RestaurantAssistant
) -> None:
    """A shared location only matters to the restaurant search ("near me")."""
    uid, chat_id = message.from_user.id, message.chat.id
    if not restaurants.is_active(uid):
        return
    async with coordinator.user_lock(uid):
        lang = user_lang(message, coordinator)
        await restaurants.handle_location(
            uid, chat_id, lang, message.location.latitude, message.location.longitude
        )


@router.message(Command("lang"))
async def cmd_lang(message: Message, coordinator: BookingCoordinator) -> None:
    uid = message.from_user.id
    arg = (message.text or "").split(maxsplit=1)[1:]
    choice = arg[0].strip().lower() if arg else ""
    if choice in ("ar", "en"):
        coordinator.prefs.set_lang(uid, choice, "manual")
        await message.answer(t(choice, "lang_set"))
    elif choice == "auto":
        coordinator.prefs.set_lang(uid, None, None)
        await message.answer(t(user_lang(message, coordinator), "lang_auto"))
    else:
        lang = user_lang(message, coordinator)
        await message.answer(t(lang, "lang_choose"), reply_markup=LANG_KEYBOARD)


MODES = ("playwright", "browser_use")


def mode_label(coordinator: BookingCoordinator, uid: int, lang: str) -> str:
    chosen = coordinator.prefs.get(uid).adapter_mode
    if chosen in MODES:
        return t(lang, f"mode_{chosen}")
    return t(lang, "mode_default", mode=t(lang, f"mode_{get_settings().adapter_mode}"))


def mode_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, f"mode_{m}"), callback_data=f"mode:{m}")]
            for m in MODES
        ]
        + [
            [
                InlineKeyboardButton(
                    text=t(
                        lang, "mode_default", mode=t(lang, f"mode_{get_settings().adapter_mode}")
                    ),
                    callback_data="mode:default",
                )
            ]
        ]
    )


def set_mode(coordinator: BookingCoordinator, uid: int, choice: str, lang: str) -> str:
    coordinator.prefs.set_adapter_mode(uid, choice if choice in MODES else None)
    return t(lang, "mode_set", mode=mode_label(coordinator, uid, lang))


@router.message(Command("mode"))
async def cmd_mode(message: Message, coordinator: BookingCoordinator) -> None:
    """Choose the site adapter: Playwright (default, no LLM) or browser-use (LLM, capped)."""
    uid, lang = message.from_user.id, user_lang(message, coordinator)
    arg = (message.text or "").split(maxsplit=1)[1:]
    choice = arg[0].strip().lower().replace("-", "_") if arg else ""
    if choice in (*MODES, "default"):
        await message.answer(set_mode(coordinator, uid, choice, lang))
    else:
        await message.answer(
            t(lang, "mode_choose", current=mode_label(coordinator, uid, lang)),
            reply_markup=mode_keyboard(lang),
        )


@router.callback_query(F.data.startswith("mode:"))
async def on_mode_button(cb: CallbackQuery, bot: Bot, coordinator: BookingCoordinator) -> None:
    lang = user_lang(cb, coordinator)
    text = set_mode(coordinator, cb.from_user.id, cb.data.split(":", 1)[1], lang)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await bot.edit_message_text(
                text, chat_id=cb.message.chat.id, message_id=cb.message.message_id
            )


@router.callback_query(F.data.startswith("lang:"))
async def on_lang_button(cb: CallbackQuery, bot: Bot, coordinator: BookingCoordinator) -> None:
    choice = cb.data.split(":", 1)[1]
    if choice in ("ar", "en"):
        coordinator.prefs.set_lang(cb.from_user.id, choice, "manual")
        text = t(choice, "lang_set")
    else:
        coordinator.prefs.set_lang(cb.from_user.id, None, None)
        text = t(user_lang(cb, coordinator), "lang_auto")
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await bot.edit_message_text(
                text, chat_id=cb.message.chat.id, message_id=cb.message.message_id
            )


def _settings_keyboard(lang: str) -> Buttons:
    return [[(t(lang, "btn_settings_lang"), "menu:lang"),
             (t(lang, "btn_settings_mode"), "menu:mode")]]  # fmt: skip


def _lang_buttons() -> Buttons:
    return [[("العربي", "lang:ar"), ("English", "lang:en")], [("تلقائي / Auto", "lang:auto")]]


def _mode_buttons(lang: str) -> Buttons:
    rows: Buttons = [[(t(lang, f"mode_{m}"), f"mode:{m}")] for m in MODES]
    default = t(lang, "mode_default", mode=t(lang, f"mode_{get_settings().adapter_mode}"))
    rows.append([(default, "mode:default")])
    return rows


async def route_menu(
    action: str,
    uid: int,
    chat_id: int,
    lang: str,
    *,
    coordinator: BookingCoordinator,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
    rawdah: RawdahAssistant,
) -> None:
    """Dispatch a /start menu button to the matching flow. Pure routing (no aiogram types), so it
    is unit-testable. Typing a request still works as a shortcut for every one of these."""
    notifier = coordinator.notifier
    if action == "flight":
        await flight.start(uid, chat_id, lang, "")
    elif action == "restaurants":
        await restaurants.show_prompt(chat_id, lang)
    elif action == "rawdah":
        await rawdah.show_info(chat_id, lang)
    elif action == "mock":
        await notifier.send(chat_id, t(lang, "menu_mock"))
    elif action == "requests":
        await notifier.send(chat_id, coordinator.status_text(uid, lang))
    elif action == "settings":
        await notifier.send(chat_id, t(lang, "menu_settings"), _settings_keyboard(lang))
    elif action == "lang":
        await notifier.send(chat_id, t(lang, "lang_choose"), _lang_buttons())
    elif action == "mode":
        await notifier.send(
            chat_id,
            t(lang, "mode_choose", current=mode_label(coordinator, uid, lang)),
            _mode_buttons(lang),
        )
    elif action == "help":
        await notifier.send(chat_id, t(lang, "help", services=services_list(lang)))


@router.callback_query(F.data.startswith("menu:"))
async def on_menu_button(
    cb: CallbackQuery,
    bot: Bot,
    coordinator: BookingCoordinator,
    rawdah: RawdahAssistant,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    chat_id = cb.message.chat.id if cb.message else uid
    await cb.answer()
    async with coordinator.user_lock(uid):
        await route_menu(
            cb.data.split(":", 1)[1], uid, chat_id, lang,
            coordinator=coordinator, flight=flight, restaurants=restaurants, rawdah=rawdah,
        )  # fmt: skip


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    coordinator: BookingCoordinator,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    uid, lang = message.from_user.id, user_lang(message, coordinator)
    async with coordinator.user_lock(uid):
        n = await coordinator.cancel_all(uid)
        _clear_flows(uid, flight, restaurants)  # also drop any in-progress flight/restaurant flow
        ctx = coordinator.conversations.get(uid)
        ctx.intent, ctx.pending, ctx.finalized = None, None, False
    await message.answer(t(lang, "cancelled" if n else "nothing_to_cancel"))


@router.message(Command("reset"))
async def cmd_reset(
    message: Message,
    coordinator: BookingCoordinator,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    uid = message.from_user.id
    _clear_flows(uid, flight, restaurants)  # a clean slate: no flow may survive /reset
    coordinator.conversations.reset(uid)
    await message.answer(t(user_lang(message, coordinator), "reset"))


# ---------------------------------------------------------------------- privacy


@router.message(Command("deletemydata"))
async def cmd_delete_my_data(message: Message, coordinator: BookingCoordinator) -> None:
    lang = user_lang(message, coordinator)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "btn_delete_yes"), callback_data="del:yes")],
            [InlineKeyboardButton(text=t(lang, "btn_delete_no"), callback_data="del:no")],
        ]
    )
    await message.answer(t(lang, "delete_confirm"), reply_markup=kb)


@router.callback_query(F.data.in_({"del:yes", "del:no"}))
async def on_delete_button(
    cb: CallbackQuery,
    bot: Bot,
    coordinator: BookingCoordinator,
    rawdah: RawdahAssistant,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    if cb.data == "del:yes":
        async with coordinator.user_lock(uid):
            counts = await coordinator.delete_user_data(uid)
            await rawdah.delete_user(uid)  # wipes ALL reminders (both rawdah and restaurant topics)
            await flight.delete_user(uid)  # drop any in-progress flight search
            await restaurants.delete_user(uid)  # drop any in-progress restaurant search
        text = t(lang, "delete_done", **counts)  # lang captured before prefs were deleted
    else:
        text = t(lang, "delete_kept")
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await bot.edit_message_text(
                text, chat_id=cb.message.chat.id, message_id=cb.message.message_id
            )


# ---------------------------------------------------------------------- admin


def _target(message: Message) -> int | None:
    arg = (message.text or "").split(maxsplit=1)[1:]
    return int(arg[0]) if arg and arg[0].strip().isdigit() else None


async def approve_user(bot: Bot, access: AccessStore, admin: int, uid: int) -> str:
    access.approve(uid)
    audit("access_approved", user=uid, by=admin)
    with contextlib.suppress(Exception):  # the user may never have started the bot
        await bot.send_message(uid, t("ar", "access_approved_user"))
    return t("ar", "access_approved_admin", uid=uid)


@router.message(Command("approve", "revoke", "users"))
async def cmd_admin(
    message: Message, bot: Bot, coordinator: BookingCoordinator, access: AccessStore
) -> None:
    uid, lang = message.from_user.id, user_lang(message, coordinator)
    cmd = (message.text or "/").split()[0].lstrip("/").split("@")[0]
    if not access.is_admin(uid):
        audit("admin_denied", user=uid, cmd=cmd)
        await message.answer(t(lang, "admin_only"))
        return
    if cmd == "users":
        ids = access.users()
        listing = "\n".join(map(str, ids))
        await message.answer(t(lang, "users_list", n=len(ids), ids=listing))
        return
    target = _target(message)
    if target is None:
        await message.answer(t(lang, "admin_usage", cmd=cmd))
        return
    if cmd == "approve":
        await message.answer(await approve_user(bot, access, uid, target))
        return
    if not access.revoke(target):
        await message.answer(t(lang, "access_env_user", uid=target))
        return
    async with coordinator.user_lock(target):
        n = await coordinator.cancel_all(target)
    audit("access_revoked", user=target, by=uid, cancelled=n)
    await message.answer(t(lang, "access_revoked_admin", uid=target, n=n))


@router.callback_query(F.data.startswith("acc:ok:"))
async def on_approve_button(cb: CallbackQuery, bot: Bot, access: AccessStore) -> None:
    if not access.is_admin(cb.from_user.id):
        await cb.answer(t("ar", "admin_only"))
        return
    target = int(cb.data.rsplit(":", 1)[1])
    text = await approve_user(bot, access, cb.from_user.id, target)
    await cb.answer("✅")
    if cb.message:
        with contextlib.suppress(Exception):
            await bot.edit_message_text(
                text, chat_id=cb.message.chat.id, message_id=cb.message.message_id
            )


# ---------------------------------------------------------------------- text


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(
    message: Message,
    bot: Bot,
    coordinator: BookingCoordinator,
    rawdah: RawdahAssistant,
    flight: FlightAssistant,
    restaurants: RestaurantAssistant,
) -> None:
    uid, chat_id = message.from_user.id, message.chat.id
    # One lock per user: replies stay in the same order as the user's messages.
    async with coordinator.user_lock(uid):
        if coordinator.has_login(uid):
            # Possibly a password: never detect language from it, never log or store it.
            await coordinator.handle_login_input(uid, chat_id, message.message_id, message.text)
            return

        text = clean_text(message.text)  # untrusted: no control/bidi characters reach the LLM
        if not text:
            return
        lang = user_lang(message, coordinator, text)

        # Exactly one flow owns a message. Whichever flow claims it, the OTHERS are cleared first,
        # so a stale flight/restaurant search can never resurface later and swallow unrelated text.
        #
        # Rawdah assistant (no Nusuk, no LLM): refuse secret data anywhere, and own any Rawdah
        # message before it can reach the booking flow / the LLM.
        if has_personal_data(text) or is_rawdah(text):
            _clear_flows(uid, flight, restaurants)
            await rawdah.handle_text(uid, chat_id, lang, text)
            return

        # Flight search (Duffel TEST mode, search + display only). Owns the message when a flight
        # search is in progress, or when the text clearly asks about flights.
        if flight.is_active(uid) or is_flight(text):
            restaurants.reset_flow(uid)
            await flight.handle_text(uid, chat_id, lang, text)
            return

        # Restaurant discovery (OpenStreetMap, discovery only). Owns the message when it's waiting
        # for a follow-up, when the text asks about restaurants, or when it's a question about a
        # still-live result list (so "لا منيو الاكل" is caught the first time, not sent to the LLM).
        if restaurants.owns_text(uid, text):
            flight.reset_flow(uid)
            await restaurants.handle_text(uid, chat_id, lang, text)
            return
        manual = coordinator.prefs.get(uid).lang_source == "manual"
        ctx = coordinator.conversations.get(uid)
        replies, progress_id = await run_with_progress(
            bot,
            chat_id,
            lang,
            respond(ctx, text, get_llm(), default_lang=lang, force_lang=lang if manual else None),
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
    uid, lang = cb.from_user.id, user_lang(cb, coordinator)
    chat_id = cb.message.chat.id if cb.message else uid
    async with coordinator.user_lock(uid):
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
