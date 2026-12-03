"""Encrypted persistence of Playwright storage_state (cookies + localStorage) per user and site.

The file name uses a hash of the user id (never the raw id), so no personal identifier appears in
any path, even locally. The file CONTENTS are Fernet-encrypted (app.core.crypto).
"""

import hashlib
import logging
import re
from pathlib import Path

from app.core.config import get_settings
from app.core.crypto import InvalidToken, decrypt_json, encrypt_json

log = logging.getLogger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9_-]")


def user_token(user_id: int | str) -> str:
    """Stable, non-identifying token for a user id (keyed by SESSION_ID_SALT)."""
    salt = get_settings().session_id_salt
    return hashlib.sha256(f"{salt}:{user_id}".encode()).hexdigest()[:24]


class SessionStore:
    def __init__(self, directory: str | Path | None = None):
        self.dir = Path(directory or get_settings().storage_states_dir)

    def _path(self, user_id: int | str, site: str) -> Path:
        return self.dir / f"{user_token(user_id)}__{_SAFE.sub('_', site)}.enc"

    def save(self, user_id: int | str, site: str, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(user_id, site)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(encrypt_json(state))
        tmp.replace(path)

    def load(self, user_id: int | str, site: str) -> dict | None:
        path = self._path(user_id, site)
        if not path.exists():
            return None
        try:
            return decrypt_json(path.read_bytes())
        except InvalidToken:
            log.warning(
                "stored session for user=%s site=%s cannot be decrypted; dropping", user_id, site
            )
            path.unlink(missing_ok=True)
            return None

    def delete(self, user_id: int | str, site: str) -> None:
        self._path(user_id, site).unlink(missing_ok=True)
