"""Fernet encryption for data at rest (browser storage_state, later Redis values and DB fields).

Key ring (rotation without downtime):
- ENCRYPTION_KEYS="new,old,..." (newest first) or ENCRYPTION_KEYS_FILE=/run/secrets/navigo_keys
  (one key per line, kept OUTSIDE .env, e.g. a Docker secret). Falls back to ENCRYPTION_KEY.
- New data is always encrypted with the first key; decryption tries every key (MultiFernet).
- `python -m app.core.crypto status`  shows how many files each key decrypts (no values).
- `python -m app.core.crypto rotate`  re-encrypts everything with the first key. When `status`
  shows only key #0, remove the old key from the ring.
The encryption key is used for nothing else (not as a token, not for signing).
"""

import json
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings

__all__ = ["InvalidToken", "decrypt_json", "encrypt_json", "fernet", "key_ring"]


def key_ring() -> list[Fernet]:
    keys = get_settings().encryption_key_ring()
    if not keys:
        raise RuntimeError(
            "no encryption key: set ENCRYPTION_KEYS, ENCRYPTION_KEYS_FILE or ENCRYPTION_KEY"
        )
    return [Fernet(k.encode()) for k in keys]


def fernet() -> MultiFernet:
    return MultiFernet(key_ring())


def encrypt_json(obj: dict) -> bytes:
    return fernet().encrypt(json.dumps(obj, separators=(",", ":")).encode())


def decrypt_json(token: bytes) -> dict:
    return json.loads(fernet().decrypt(token))


def key_index(token: bytes) -> int | None:
    """Which key of the ring decrypts this token (0 = current), None if none does."""
    for i, f in enumerate(key_ring()):
        try:
            f.decrypt(token)
            return i
        except InvalidToken:
            continue
    return None


def _files() -> list[Path]:
    d = Path(get_settings().storage_states_dir)
    return sorted(d.glob("*.enc")) if d.exists() else []


def status() -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in _files():
        i = key_index(f.read_bytes())
        label = "undecryptable" if i is None else f"key#{i}"
        counts[label] = counts.get(label, 0) + 1
    return counts


def rotate() -> int:
    """Re-encrypt every file with the current (first) key. Atomic per file."""
    mf, n = fernet(), 0
    for f in _files():
        token = f.read_bytes()
        if key_index(token) == 0:
            continue
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(mf.rotate(token))
        tmp.replace(f)
        n += 1
    return n


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "rotate":
        print(f"re-encrypted {rotate()} file(s) with the current key")
    print(f"keys in ring: {len(key_ring())}; files per key: {status() or 'none'}")
