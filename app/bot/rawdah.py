"""Rawdah reminder assistant: the Telegram-facing logic for the /rawdah feature.

This module NEVER contacts Nusuk (or any site): no browser, no HTTP, no adapter. It only reads
the user's message, schedules Telegram reminders (via ReminderStore), and sends text (via the
Notifier). All detection is deterministic (no LLM), so nothing the user types about Nusuk is sent
to Gemini.
"""

import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from app.agent.reminders import Reminder, ReminderStore, new_id
from app.agent.when import normalize, parse_when
from app.bot.booking import Buttons, Notifier
from app.bot.texts import fmt_when, hours_text, join_and, t
from app.core.audit import audit
from app.core.config import get_settings

log = logging.getLogger(__name__)

# Secret data we must never accept here (CLAUDE.md: OTP/passwords/passport are the user's; the
# bot never asks for them). Matching any of these makes the bot refuse and drop the message.
_PERSONAL = re.compile(
    r"(الرقم السري|الباسورد|الباسوورد|كلمة الس|كلمة المرور|باسورد|password|passcode|\bpin\b"
    r"|\botp\b|رمز التحقق|كود التحقق|رمز الدخول|one[\s-]?time|رقم الجواز|رقم جواز"
    r"|passport\s*(no|number|#)|رقم الهوية|الهوية الوطنية|رقم الاقامة|رقم الإقامة|iqama"
    r"|national\s*id|رقم التأشيرة|visa\s*(no|number))",
    re.I,
)
# Is this message about Rawdah at all (routing: non-Rawdah text goes to the normal booking flow).
_RAWDAH = re.compile(r"(الروضة|الروضه|روضة|روضه|rawdah|rawda)", re.I)
# The user asking to be reminded.
_REMIND = re.compile(r"(فكرني|فكّرني|ذكرني|ذكّرني|نبهني|نبّهني|افتكر|افكرني|remind|alert\s*me)", re.I)
# The user stating their confirmed permit / appointment time (-> remind before it).
_PERMIT = re.compile(
    r"(ميعادي|ميعاد تصريحي|ميعاد التصريح|ميعاد الزيارة|تصريحي|عندي تصريح|معايا تصريح|حجزت"
    r"|permit|appointment|my\s+visit|i\s+booked)",
    re.I,
)


def has_personal_data(text: str) -> bool:
    return bool(_PERSONAL.search(text))


def is_rawdah(text: str) -> bool:
    return bool(_RAWDAH.search(text))


def classify(text: str, now_local: datetime) -> tuple[str, datetime | None]:
    """Return (kind, when). kind: refuse | previsit | once | needs_time | info.
    `when` is a naive wall-clock datetime for previsit/once, else None."""
    if has_personal_data(text):
        return "refuse", None
    when = parse_when(normalize(text), now_local)
    wants_permit = bool(_PERMIT.search(text))
    wants_remind = bool(_REMIND.search(text))
    if when is not None:
        if wants_permit and not wants_remind:
            return "previsit", when
        return "once", when
    if wants_remind or wants_permit:
        return "needs_time", None
    return "info", None


class RawdahAssistant:
    """Owns nothing Telegram-specific beyond the Notifier, so it is unit-testable offline."""

    def __init__(
        self,
        store: ReminderStore,
        notifier: Notifier,
        *,
        timezone: str | None = None,
        offsets_hours: list[float] | None = None,
        horizon_days: int | None = None,
        max_per_user: int | None = None,
        clock: Callable[[], float] = time.time,
    ):
        s = get_settings()
        self.store = store
        self.notifier = notifier
        self.tz = ZoneInfo(timezone or s.reminder_timezone)
        self.offsets = sorted(offsets_hours or s.reminder_previsit_offsets_hours, reverse=True)
        self.horizon_days = horizon_days or s.reminder_horizon_days
        self.max_per_user = max_per_user or s.reminder_max_per_user
        self.clock = clock

    # --- timezone helpers (user types wall-clock; we store epoch) ---
    def _now_local(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), self.tz).replace(tzinfo=None)

    def _to_epoch(self, naive_local: datetime) -> float:
        return naive_local.replace(tzinfo=self.tz).timestamp()

    def _local(self, epoch: float) -> datetime:
        return datetime.fromtimestamp(epoch, self.tz).replace(tzinfo=None)

    # --- entry points ---
    async def handle_text(self, user_id: int, chat_id: int, lang: str, text: str) -> bool:
        """Handle a Rawdah-related free-text message. Returns True (it owns the message)."""
        kind, when = classify(text, self._now_local())
        if kind == "refuse":
            audit("rawdah_personal_data_refused", user=user_id)
            await self.notifier.send(chat_id, t(lang, "rawdah_refuse_personal"))
            return True
        if kind == "info":
            await self.notifier.send(chat_id, t(lang, "rawdah_info"))
            return True
        if kind == "needs_time":
            await self.notifier.send(chat_id, t(lang, "rawdah_needs_time"))
            return True

        assert when is not None
        epoch = self._to_epoch(when)
        now = self.clock()
        if epoch <= now:
            await self.notifier.send(chat_id, t(lang, "rawdah_past"))
            return True
        if epoch > now + self.horizon_days * 86400:
            await self.notifier.send(chat_id, t(lang, "rawdah_too_far", days=self.horizon_days))
            return True
        if self.store.count_active(user_id, topic="rawdah") >= self.max_per_user:
            await self.notifier.send(chat_id, t(lang, "rawdah_limit", n=self.max_per_user))
            return True
        if kind == "once":
            await self._create_once(user_id, chat_id, lang, epoch)
        else:
            await self._create_previsit(user_id, chat_id, lang, epoch)
        return True

    async def show_info(self, chat_id: int, lang: str) -> None:
        await self.notifier.send(chat_id, t(lang, "rawdah_info"))

    async def list_reminders(self, user_id: int, chat_id: int, lang: str) -> None:
        # ALL the user's reminders (Rawdah + restaurant), so a reminder they set never vanishes.
        active = self.store.list_active(user_id)
        if not active:
            await self.notifier.send(chat_id, t(lang, "rawdah_list_empty"))
            return
        lines = [t(lang, "rawdah_list_head")]
        buttons: Buttons = []
        for n, r in enumerate(active, 1):
            if r.topic == "restaurant":
                name = (r.note or "").splitlines()[0].strip()
                desc = t(lang, "rawdah_kind_restaurant")
                if name:
                    desc = f"{desc} — {name}"
                anchor = r.fire_at
            else:
                desc = t(
                    lang, "rawdah_kind_previsit" if r.kind == "previsit" else "rawdah_kind_once"
                )
                anchor = r.permit_at if (r.kind == "previsit" and r.permit_at) else r.fire_at
            when = fmt_when(self._local(anchor), lang)
            lines.append(t(lang, "rawdah_list_item", n=n, desc=desc, when=when))
            buttons.append([(f"{t(lang, 'btn_rawdah_cancel')} {n}", f"rem:cancel:{r.id}")])
        await self.notifier.send(chat_id, "\n".join(lines), buttons)

    async def cancel(self, user_id: int, chat_id: int, lang: str, rid: str) -> None:
        r = self.store.cancel(user_id, rid)
        if r is not None:
            audit("rawdah_reminder_cancelled", user=user_id, kind=r.kind)
        await self.notifier.send(
            chat_id, t(lang, "rawdah_cancelled" if r is not None else "rawdah_cancel_notfound")
        )

    async def deliver(self, event: dict) -> None:
        """Render a `reminder_due` event into a Telegram message (bot-side consumer)."""
        chat_id, lang = event.get("chat_id"), event.get("lang", "ar")
        if chat_id is None:
            return
        if event.get("kind") == "previsit":
            lead = event.get("lead_hours")
            lead_txt = hours_text(lead if lead is not None else 1, lang)
            text = t(lang, "rawdah_due_previsit", lead=lead_txt)
        else:
            text = t(lang, "rawdah_due_once")
            note = event.get("note")
            if note:
                text += f"\n📝 {note}"
        await self.notifier.send(chat_id, text)
        audit("rawdah_reminder_delivered", user=event.get("user_id"), kind=event.get("kind"))

    async def delete_user(self, user_id: int) -> int:
        return self.store.delete_user(user_id)

    # --- internals ---
    async def _create_once(self, user_id: int, chat_id: int, lang: str, fire_epoch: float) -> None:
        self.store.add(
            Reminder(
                id=new_id(),
                user_id=user_id,
                chat_id=chat_id,
                kind="once",
                fire_at=fire_epoch,
                lang=lang,
            )
        )
        audit("rawdah_reminder_set", user=user_id, kind="once")
        await self.notifier.send(
            chat_id, t(lang, "rawdah_once_set", when=fmt_when(self._local(fire_epoch), lang))
        )

    async def _create_previsit(
        self, user_id: int, chat_id: int, lang: str, permit_epoch: float
    ) -> None:
        now = self.clock()
        future = [h for h in self.offsets if permit_epoch - h * 3600 > now]
        when = fmt_when(self._local(permit_epoch), lang)
        if not future:
            await self.notifier.send(chat_id, t(lang, "rawdah_previsit_too_soon", when=when))
            return
        self.store.add(
            Reminder(
                id=new_id(),
                user_id=user_id,
                chat_id=chat_id,
                kind="previsit",
                fire_at=permit_epoch - future[0] * 3600,
                lang=lang,
                permit_at=permit_epoch,
                offsets_hours=future,
            )
        )
        audit("rawdah_reminder_set", user=user_id, kind="previsit")
        offsets_txt = join_and([hours_text(h, lang) for h in future], lang)
        await self.notifier.send(
            chat_id, t(lang, "rawdah_previsit_set", when=when, offsets=offsets_txt)
        )


def cancel_callback(rid: str) -> str:
    return f"rem:cancel:{rid}"


def parse_cancel(data: str) -> str | None:
    parts = data.split(":")
    return parts[2] if len(parts) == 3 and parts[:2] == ["rem", "cancel"] else None
