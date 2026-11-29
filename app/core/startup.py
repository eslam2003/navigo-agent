"""Startup safety checks shared by the bot, the Celery worker/beat and the API.

With APP_ENV=production the process REFUSES to start while a configured secret is known to be
leaked (see SECURITY.md incident log). Leaked secrets are recorded only as short fingerprints in
security/leaked_fingerprints.json: the first 16 hex chars of SHA-256 over a domain-separated
value. That is 64 bits of a hash of a high-entropy random token, enough to recognise the same
secret, useless for recovering it. Rotating the secret makes the check pass automatically.
"""

import hashlib
import json
import logging
from pathlib import Path

from app.core.config import Settings, get_settings

log = logging.getLogger(__name__)
LEAKS_FILE = Path(__file__).resolve().parents[2] / "security" / "leaked_fingerprints.json"
CHECKED = ("telegram_bot_token", "gemini_api_key", "encryption_key")


def fingerprint(value: str) -> str:
    return hashlib.sha256(b"navigo-leak-v1:" + value.encode()).hexdigest()[:16]


def _values(settings: Settings, name: str) -> list[str]:
    if name == "encryption_key":  # every key of the ring counts
        return settings.encryption_key_ring()
    secret = getattr(settings, name, None)
    return [secret.get_secret_value()] if secret is not None else []


def load_leaks(path: Path | None = None) -> dict:
    path = path or LEAKS_FILE  # resolved at call time
    if not path.exists():
        return {"incidents": []}
    return json.loads(path.read_text(encoding="utf-8"))


def leaked_settings(settings: Settings, leaks: dict) -> list[tuple[str, str]]:
    """(setting name, incident date) for every configured secret that is known to be leaked."""
    hits = []
    for incident in leaks.get("incidents", []):
        prints = incident.get("fingerprints", {})
        for name in CHECKED:
            for value in _values(settings, name):
                if fingerprint(value) in prints.get(name, []):
                    hits.append((name, incident.get("date", "?")))
                    break
    return hits


def startup_problems(settings: Settings, leaks: dict | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors block startup in production only."""
    errors, warnings = [], []
    if leaks is None and not LEAKS_FILE.exists():
        # fail closed: an image built without the registry must not look "clean"
        errors.append(f"leak registry missing ({LEAKS_FILE.name}): cannot verify secrets")
    for name, date in leaked_settings(settings, load_leaks() if leaks is None else leaks):
        errors.append(
            f"{name.upper()} is a LEAKED secret (incident {date}): rotate it first "
            "(SECURITY.md sections 7 and 8)"
        )
    if not settings.admin_user_ids:
        warnings.append("ADMIN_USER_IDS is empty: nobody can use or approve the bot")
    return errors, warnings


def enforce_startup(component: str, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    errors, warnings = startup_problems(s)
    for w in warnings:
        log.warning("%s startup: %s", component, w)
    if not errors:
        return
    if s.app_env == "production":
        for e in errors:
            log.critical("%s refuses to start: %s", component, e)
        raise SystemExit(f"{component}: refusing to start in production: {'; '.join(errors)}")
    for e in errors:  # development: allowed by the owner's decision, but never silently
        log.warning("%s startup (dev, accepted risk): %s", component, e)
