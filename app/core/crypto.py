"""Fernet encryption for data at rest (browser storage_state). Passwords are never stored."""

import json

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

__all__ = ["InvalidToken", "decrypt_json", "encrypt_json", "fernet"]


def fernet() -> Fernet:
    return Fernet(get_settings().encryption_key.get_secret_value().encode())


def encrypt_json(obj: dict) -> bytes:
    return fernet().encrypt(json.dumps(obj, separators=(",", ":")).encode())


def decrypt_json(token: bytes) -> dict:
    return json.loads(fernet().decrypt(token))
