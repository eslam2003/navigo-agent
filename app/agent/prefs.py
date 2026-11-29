"""Per-user preferences that must survive bot restarts (language, adapter mode)."""

import re
from dataclasses import dataclass
from typing import Literal

LangSource = Literal["manual", "written", "telegram"]
_AR = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]{2,}")


@dataclass
class UserPrefs:
    lang: str | None = None
    lang_source: LangSource | None = None
    adapter_mode: str | None = None  # None = default from settings


class PrefsStore:
    """In-memory (tests)."""

    def __init__(self):
        self._data: dict[int, dict[str, str]] = {}

    def _load(self, user_id: int) -> dict[str, str]:
        return dict(self._data.get(user_id, {}))

    def _save(self, user_id: int, fields: dict[str, str | None]) -> None:
        cur = self._data.setdefault(user_id, {})
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v

    def get(self, user_id: int) -> UserPrefs:
        d = self._load(user_id)
        return UserPrefs(d.get("lang"), d.get("lang_source"), d.get("adapter_mode"))  # type: ignore[arg-type]

    def set_lang(self, user_id: int, lang: str | None, source: LangSource | None) -> None:
        self._save(user_id, {"lang": lang, "lang_source": source})

    def set_adapter_mode(self, user_id: int, mode: str | None) -> None:
        self._save(user_id, {"adapter_mode": mode})

    def delete(self, user_id: int) -> None:
        self._data.pop(user_id, None)


class RedisPrefsStore(PrefsStore):
    def __init__(self, redis_client, prefix: str = "navigo:"):
        super().__init__()
        self.r = redis_client
        self.prefix = prefix

    def _key(self, user_id: int) -> str:
        return f"{self.prefix}user:{user_id}:prefs"

    def _load(self, user_id: int) -> dict[str, str]:
        return self.r.hgetall(self._key(user_id)) or {}

    def delete(self, user_id: int) -> None:
        self.r.delete(self._key(user_id))

    def _save(self, user_id: int, fields: dict[str, str | None]) -> None:
        key = self._key(user_id)
        drop = [k for k, v in fields.items() if v is None]
        keep = {k: v for k, v in fields.items() if v is not None}
        pipe = self.r.pipeline()
        if drop:
            pipe.hdel(key, *drop)
        if keep:
            pipe.hset(key, mapping=keep)
        pipe.execute()


def detect_written_language(text: str) -> str | None:
    if _AR.search(text):
        return "ar"
    if _LATIN.search(text):
        return "en"
    return None


def resolve_language(
    prefs: PrefsStore, user_id: int, telegram_code: str | None, text: str | None = None
) -> str:
    """Which language to answer in.

    1. A manual choice (/lang) always wins.
    2. Free text: the language the user just wrote in (and remember it).
    3. Commands / buttons: the language the user last wrote in, even across restarts.
    4. First contact: Telegram's language_code.
    """
    p = prefs.get(user_id)
    if p.lang_source == "manual" and p.lang:
        return p.lang
    if text and not text.startswith("/"):
        written = detect_written_language(text)
        if written:
            if written != p.lang or p.lang_source != "written":
                prefs.set_lang(user_id, written, "written")
            return written
    if p.lang:
        return p.lang
    code = (telegram_code or "").lower()
    return "en" if code.startswith("en") else "ar"
