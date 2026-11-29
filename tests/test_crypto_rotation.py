"""MultiFernet key ring: rotation without downtime, keys outside .env, leak check per key."""

import pytest
from cryptography.fernet import Fernet

from app.adapters.session_store import SessionStore
from app.core import crypto
from app.core.config import get_settings


@pytest.fixture
def keys(monkeypatch, tmp_path):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("STORAGE_STATES_DIR", str(tmp_path))
    monkeypatch.delenv("ENCRYPTION_KEYS", raising=False)

    def use(ring: list[str]):
        monkeypatch.setenv("ENCRYPTION_KEYS", ",".join(ring))
        get_settings.cache_clear()

    yield old, new, use, tmp_path
    get_settings.cache_clear()


def test_rotate_old_to_new_then_drop_old(keys):
    old, new, use, d = keys
    use([old])
    store = SessionStore(d)
    store.save(1, "mock", {"cookies": [{"name": "s", "value": "v"}]})
    assert crypto.status() == {"key#0": 1}

    use([new, old])  # new key first: still readable, new data encrypted with `new`
    assert store.load(1, "mock")["cookies"][0]["value"] == "v"
    assert crypto.status() == {"key#1": 1}
    assert crypto.rotate() == 1 and crypto.rotate() == 0  # idempotent
    assert crypto.status() == {"key#0": 1}

    use([new])  # old key removed: everything still decrypts
    assert store.load(1, "mock")["cookies"][0]["value"] == "v"
    use([old])  # and the old key alone can no longer read it
    assert crypto.status() == {"undecryptable": 1}


def test_keys_from_a_separate_file(keys, monkeypatch):
    old, new, use, d = keys
    f = d / "keys.txt"
    f.write_text(f"{new}\n{old}\n", encoding="utf-8")
    monkeypatch.setenv("ENCRYPTION_KEYS_FILE", str(f))
    get_settings.cache_clear()
    assert get_settings().encryption_key_ring() == [new, old]
    token = crypto.encrypt_json({"a": 1})
    assert crypto.key_index(token) == 0 and crypto.decrypt_json(token) == {"a": 1}


def test_fallback_to_single_encryption_key(keys, monkeypatch):
    monkeypatch.delenv("ENCRYPTION_KEYS", raising=False)
    get_settings.cache_clear()
    assert len(get_settings().encryption_key_ring()) == 1  # ENCRYPTION_KEY from conftest


def test_leak_check_covers_every_key_in_the_ring(keys):
    from app.core import startup

    old, new, use, _ = keys
    use([new, old])
    leaks = {"incidents": [{"date": "x", "fingerprints": {
        "encryption_key": [startup.fingerprint(old)]}}]}  # fmt: skip
    assert startup.leaked_settings(get_settings(), leaks) == [("encryption_key", "x")]
    use([new])
    assert startup.leaked_settings(get_settings(), leaks) == []


def test_empty_key_ring_variable_falls_back_to_encryption_key(monkeypatch):
    """docker compose passes unset variables as empty strings (`ENCRYPTION_KEYS=`)."""
    from app.core.config import get_settings

    for empty in ("", " , "):
        monkeypatch.setenv("ENCRYPTION_KEYS", empty)
        get_settings.cache_clear()
        assert len(get_settings().encryption_key_ring()) == 1  # ENCRYPTION_KEY from conftest
    get_settings.cache_clear()
