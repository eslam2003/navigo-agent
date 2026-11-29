"""Who may use the bot, how fast, and what input is acceptable.

Order for every update (AccessMiddleware, before any handler, LLM or browser):
1. allowlist: ADMIN_USER_IDS + ALLOWED_USER_IDS (.env) + users approved by an admin (Redis).
   Strangers get a polite refusal (throttled), admins get one approval request per stranger,
   nothing about the stranger is stored except the audit log line.
2. per-user token bucket (USER_RATE_PER_MINUTE, burst USER_RATE_BURST).
3. text length (MAX_MESSAGE_CHARS). Control characters are stripped by `clean_text`.
"""

import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot.texts import t
from app.core.config import get_settings

log = logging.getLogger(__name__)
audit = logging.getLogger("navigo.audit")  # persisted to the audit table in Phase 7 (P6)

REFUSAL_EVERY = 600.0  # seconds between refusals to the same stranger
ADMIN_PING_EVERY = 24 * 3600.0  # one approval request per stranger per day
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


def clean_text(text: str) -> str:
    """NFC-normalize and drop control / bidi-override characters (keeps \\n and \\t)."""
    return _CONTROL.sub("", unicodedata.normalize("NFC", text)).strip()


LOGIN_LIMITS = {"username": 128, "password": 256, "captcha": 32}


def valid_login_value(field_name: str | None, value: str) -> bool:
    """Format check before anything is sent to a site (no newlines, sane lengths, OTP digits)."""
    if not value or "\n" in value or "\r" in value:
        return False
    if field_name == "otp":
        return re.fullmatch(r"\d{4,8}", value.strip()) is not None
    return len(value) <= LOGIN_LIMITS.get(field_name or "", 256)


# ---------------------------------------------------------------------- allowlist


class AccessStore:
    """In-memory approvals (tests); RedisAccessStore persists them."""

    def __init__(self):
        self._approved: set[int] = set()

    def _members(self) -> set[int]:
        return self._approved

    def _add(self, uid: int) -> None:
        self._approved.add(uid)

    def _remove(self, uid: int) -> None:
        self._approved.discard(uid)

    @staticmethod
    def admins() -> set[int]:
        return set(get_settings().admin_user_ids)

    def is_admin(self, uid: int) -> bool:
        return uid in self.admins()

    def is_allowed(self, uid: int) -> bool:
        s = get_settings()
        return uid in self.admins() or uid in set(s.allowed_user_ids) or uid in self._members()

    def approve(self, uid: int) -> None:
        self._add(uid)

    def revoke(self, uid: int) -> bool:
        """False when the user is allowed by .env (admins / ALLOWED_USER_IDS): edit .env."""
        s = get_settings()
        self._remove(uid)
        return uid not in self.admins() and uid not in set(s.allowed_user_ids)

    def users(self) -> list[int]:
        s = get_settings()
        return sorted(self.admins() | set(s.allowed_user_ids) | self._members())


class RedisAccessStore(AccessStore):
    def __init__(self, redis_client, prefix: str = "navigo:"):
        super().__init__()
        self.r, self.key = redis_client, f"{prefix}approved_users"

    def _members(self) -> set[int]:
        return {int(x) for x in self.r.smembers(self.key)}

    def _add(self, uid: int) -> None:
        self.r.sadd(self.key, uid)

    def _remove(self, uid: int) -> None:
        self.r.srem(self.key, uid)


# ---------------------------------------------------------------------- rate limit


@dataclass
class TokenBucket:
    rate_per_minute: float
    burst: int
    clock: Callable[[], float] = time.monotonic
    _state: dict[int, tuple[float, float]] = field(default_factory=dict)

    def allow(self, uid: int) -> bool:
        now = self.clock()
        tokens, last = self._state.get(uid, (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last) * self.rate_per_minute / 60.0)
        if tokens < 1.0:
            self._state[uid] = (tokens, now)
            return False
        self._state[uid] = (tokens - 1.0, now)
        return True


# ---------------------------------------------------------------------- middleware


def stranger_lang(user) -> str:
    """Language for someone we store nothing about: Telegram's language_code only."""
    return "ar" if (getattr(user, "language_code", "") or "").startswith("ar") else "en"


def approve_keyboard(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✅ Approve", callback_data=f"acc:ok:{uid}")]]
    )


class AccessMiddleware(BaseMiddleware):
    def __init__(self, store: AccessStore, clock: Callable[[], float] = time.monotonic):
        s = get_settings()
        self.store = store
        self.clock = clock
        self.bucket = TokenBucket(s.user_rate_per_minute, s.user_rate_burst, clock)
        self.max_chars = s.max_message_chars
        self._refused: dict[int, float] = {}
        self._pinged: dict[int, float] = {}
        self._slowed: dict[int, float] = {}

    def _due(self, seen: dict[int, float], uid: int, every: float) -> bool:
        now = self.clock()
        if now - seen.get(uid, -1e18) < every:
            return False
        seen[uid] = now
        return True

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Message | CallbackQuery,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return None
        uid = user.id
        if not self.store.is_allowed(uid):
            await self._deny(event, user, data)
            return None
        lang = self._known_lang(uid, user, data)
        if not self.bucket.allow(uid):
            audit.info("event=rate_limited user=%s", uid)
            if isinstance(event, CallbackQuery):
                await event.answer("⏳")
            elif self._due(self._slowed, uid, 30.0):
                await event.answer(t(lang, "rate_limited"))
            return None
        text = getattr(event, "text", None)
        if isinstance(event, Message) and text and len(text) > self.max_chars:
            audit.info("event=input_rejected user=%s reason=too_long len=%d", uid, len(text))
            await event.answer(t(lang, "too_long", max=self.max_chars))
            return None
        return await handler(event, data)

    @staticmethod
    def _known_lang(uid: int, user, data: dict) -> str:
        coordinator = data.get("coordinator")
        prefs = getattr(coordinator, "prefs", None)
        saved = prefs.get(uid).lang if prefs is not None else None
        return saved or stranger_lang(user)

    async def _deny(self, event, user, data) -> None:
        uid = user.id
        # Only the id: no name, no message text (a stranger's data is not ours to keep).
        audit.warning("event=access_denied user=%s kind=%s", uid, type(event).__name__)
        lang = stranger_lang(user)
        if isinstance(event, CallbackQuery):
            await event.answer(t(lang, "access_denied_short"), show_alert=False)
        elif self._due(self._refused, uid, REFUSAL_EVERY):
            await event.answer(t(lang, "access_denied"))
        bot = data.get("bot")
        if bot is not None and self._due(self._pinged, uid, ADMIN_PING_EVERY):
            for admin in self.store.admins():
                try:
                    await bot.send_message(
                        admin,
                        t("ar", "access_request", uid=uid),
                        reply_markup=approve_keyboard(uid),
                    )
                except Exception:
                    log.warning("could not notify admin %s about an access request", admin)
