"""Verify that a rotated secret is really dead, and that the current one works.

    uv run python scripts/check_revoked.py telegram
    uv run python scripts/check_revoked.py gemini

The OLD value is read with a hidden prompt (getpass): it is never echoed, logged, stored or
written anywhere. The CURRENT value comes from .env via get_settings(). Only HTTP status codes
are printed. Exit code 0 = old rejected AND current works.
"""

import getpass
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings

GEMINI_MODELS = "https://generativelanguage.googleapis.com/v1beta/models"


def telegram_status(token: str) -> int:
    # The token is part of the URL: never log this request (no logging is configured here).
    return httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15).status_code


def gemini_status(key: str) -> int:
    return httpx.get(GEMINI_MODELS, headers={"x-goog-api-key": key}, timeout=15).status_code


CHECKS = {
    "telegram": (telegram_status, lambda s: s.telegram_bot_token, {401, 404}),
    "gemini": (gemini_status, lambda s: s.gemini_api_key, {400, 401, 403}),
}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in CHECKS:
        print(f"usage: check_revoked.py {{{'|'.join(CHECKS)}}}")
        return 2
    status_of, current_of, rejected = CHECKS[argv[1]]
    old = getpass.getpass(f"OLD {argv[1]} secret (hidden, not stored): ").strip()
    ok = True
    if old:
        code = status_of(old)
        old = ""  # drop our reference
        dead = code in rejected
        print(f"old {argv[1]} secret: {'REVOKED' if dead else 'STILL WORKS!'} ({code})")
        ok &= dead
    else:
        print("no old value given: skipped the revocation check")
        ok = False
    current = current_of(get_settings()).get_secret_value()
    code = status_of(current)
    print(f"current {argv[1]} secret from .env: {'OK' if code == 200 else 'FAILS'} ({code})")
    ok &= code == 200
    if old == "" and ok:
        print("Record the result in SECURITY.md section 8.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
