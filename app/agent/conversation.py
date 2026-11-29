"""Per-user conversation memory (short-lived, ~30 min) and LLM-free confirmation detection."""

import re
import time
from dataclasses import dataclass, field
from typing import Literal

from app.agent.intent import BookingIntent

Pending = Literal["service", "date", "confirm", "offer_monitor"]
MAX_TURNS = 8


@dataclass
class Turn:
    role: Literal["user", "bot"]
    text: str


Effect = Literal["start_booking", "monitor_request", "status", "cancel"]


@dataclass
class ConversationContext:
    intent: BookingIntent | None = None
    pending: Pending | None = None
    history: list[Turn] = field(default_factory=list)
    updated_at: float = field(default_factory=time.monotonic)
    finalized: bool = False  # the current intent was confirmed and handed to the booking flow
    request_id: str | None = None  # request the conversation is about (e.g. monitoring offer)
    effect: Effect | None = None  # set by the dialogue, consumed (and cleared) by the bot layer

    def add(self, role: Literal["user", "bot"], text: str) -> None:
        self.history.append(Turn(role, text))
        del self.history[:-MAX_TURNS]

    def history_text(self, last: int = 6) -> str:
        return "\n".join(f"{t.role}: {t.text}" for t in self.history[-last:])


class ConversationStore:
    """In-memory store with TTL. Swap for Redis later without changing callers."""

    def __init__(self, ttl_seconds: float = 30 * 60, clock=time.monotonic):
        self.ttl = ttl_seconds
        self._clock = clock
        self._data: dict[int, ConversationContext] = {}

    def get(self, user_id: int) -> ConversationContext:
        ctx = self._data.get(user_id)
        now = self._clock()
        if ctx is None or now - ctx.updated_at > self.ttl:
            ctx = ConversationContext(updated_at=now)
            self._data[user_id] = ctx
        return ctx

    def touch(self, user_id: int) -> None:
        if user_id in self._data:
            self._data[user_id].updated_at = self._clock()

    def reset(self, user_id: int) -> None:
        self._data.pop(user_id, None)


# ------------------------------------------------------------------ yes / no without an LLM

_YES = {
    "اه", "آه", "ايوه", "أيوه", "ايوة", "أيوة", "ايوا", "أيوا", "مظبوط", "مضبوط", "صح", "تمام",
    "ماشي", "اوكي", "أوكي", "اوك", "موافق", "بالظبط", "اكيد", "أكيد", "يلا", "كده", "طيب",
    "ok", "okay", "yes", "yep", "yeah", "y", "correct", "sure", "right", "exactly", "👍", "✅",
}  # fmt: skip
_NO = {"لا", "لأ", "لاء", "لاا", "no", "nope", "nah", "n", "غلط", "👎", "❌"}
_THANKS = {
    "شكرا", "شكراً", "متشكر", "متشكرين", "مرسي", "ميرسي", "تسلم", "تسلملي", "حبيبي", "جزاك",
    "الله", "خيرا", "خير", "يا", "باشا", "معلم", "كتير", "جدا", "thanks", "thank", "you", "thx",
    "ty", "great", "perfect", "cool", "nice", "🙏", "❤️", "♥", "🌹",
}  # fmt: skip
_NO_PHRASES = ("مش مظبوط", "مش كده", "مش صح", "not right", "not correct", "that's wrong")
_PUNCT = re.compile(r"[^\w\s👍✅👎❌]", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return _PUNCT.sub(" ", text.lower()).split()


def classify_reply(text: str) -> Literal["yes", "no"] | None:
    """'yes'/'no' only when the WHOLE message is a confirmation; questions return None."""
    if "?" in text or "؟" in text:
        return None
    low = text.lower().strip()
    if any(p in low for p in _NO_PHRASES):
        return "no"
    toks = _tokens(text)
    if not toks or len(toks) > 4:
        return None
    if all(t in _YES for t in toks):
        return "yes"
    if toks[0] in _NO and all(t in _NO or t in {"خلاص", "شكرا"} for t in toks):
        return "no"
    return None


def is_acknowledgement(text: str) -> bool:
    """'تمام', 'ماشي', 'شكراً', 'ok', 'thanks' … — a closing remark, not a new request."""
    if "?" in text or "؟" in text:
        return False
    toks = _tokens(text)
    if not toks or len(toks) > 6:
        return False
    return all(t in _YES or t in _THANKS for t in toks)
