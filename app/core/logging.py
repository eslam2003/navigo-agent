"""Logging setup with a redaction filter so secrets never reach log output."""

import logging
import re

# Telegram bot tokens, Google API keys (AIza... and AQ.... formats), Fernet keys, bearer tokens.
_PATTERNS = [
    re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"AQ\.[0-9A-Za-z_-]{30,}"),
    # Duffel API tokens (test or live) — masked even if they appear bare, not just after "Bearer".
    re.compile(r"duffel_(?:test|live)_[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]{16,}"),
    re.compile(r"(?i)(x-goog-api-key['\"]?\s*[:=]\s*['\"]?)[^'\"\s,}]+"),
    # credentials inside connection URLs: redis://:pw@host, postgresql://user:pw@host
    re.compile(r"([a-z][a-z0-9+.-]*://[^:/@\s]*:)[^@\s]+(?=@)"),
    # Fernet tokens (encrypted sessions/values): never useful in logs
    re.compile(r"gAAAAA[A-Za-z0-9_=-]{20,}"),
    # key=value / key: value / "key": "value" for sensitive names (password, otp, cookies, ...)
    re.compile(
        r"(?i)([\"']?\b(?:password|passwd|pwd|secret|token|api[_-]?key|otp|one[_-]?time[_ -]?code"
        r"|cookie|set-cookie|session(?:id|_id)?|mb_session|authorization|captcha_answer)\b[\"']?"
        r"\s*[:=]\s*[\"']?)[^\"'\s,;&}]+"
    ),
    # "OTP for demo: 123456" / "code is 123456" style messages
    re.compile(r"(?i)(\b(?:otp|one-time code|verification code|code)\b[^\n\d]{0,30}?)\d{4,8}\b"),
    # cookie values inside storage_state dumps
    re.compile(r"(\"value\"\s*:\s*\")[^\"]+"),
]


def redact(text: str) -> str:
    for p in _PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "***", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        red = redact(msg)
        if red != msg:
            record.msg, record.args = red, None
        return True


def setup_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # httpx logs full URLs; Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
