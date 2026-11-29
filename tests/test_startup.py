"""Production refuses to start while a configured secret matches a recorded leak."""

import json
import logging

import pytest

from app.core import startup
from app.core.config import Settings

LEAKED_TOKEN = "123456:LEAKED_TOKEN_NOT_REAL_xxxxxxxxxxxxxxxxxxxx"


def leaks_for(value: str) -> dict:
    fp = startup.fingerprint(value)
    return {"incidents": [{"date": "2026-11-28", "fingerprints": {"telegram_bot_token": [fp]}}]}


def settings(env: str, token: str) -> Settings:
    return Settings(app_env=env, telegram_bot_token=token, admin_user_ids="1")


def test_fingerprint_is_short_and_does_not_contain_the_secret():
    fp = startup.fingerprint(LEAKED_TOKEN)
    assert len(fp) == 16 and "LEAKED" not in fp
    assert fp != startup.fingerprint(LEAKED_TOKEN + "x")


def test_production_refuses_a_leaked_secret(monkeypatch, tmp_path):
    f = tmp_path / "leaks.json"
    f.write_text(json.dumps(leaks_for(LEAKED_TOKEN)))
    monkeypatch.setattr(startup, "LEAKS_FILE", f)
    with pytest.raises(SystemExit) as e:
        startup.enforce_startup("bot", settings("production", LEAKED_TOKEN))
    assert "TELEGRAM_BOT_TOKEN is a LEAKED secret" in str(e.value)
    assert LEAKED_TOKEN not in str(e.value)


def test_rotated_secret_passes_in_production(monkeypatch, tmp_path):
    f = tmp_path / "leaks.json"
    f.write_text(json.dumps(leaks_for(LEAKED_TOKEN)))
    monkeypatch.setattr(startup, "LEAKS_FILE", f)
    startup.enforce_startup("bot", settings("production", "999:ROTATED_" + "y" * 30))


def test_dev_only_warns(monkeypatch, tmp_path, caplog):
    f = tmp_path / "leaks.json"
    f.write_text(json.dumps(leaks_for(LEAKED_TOKEN)))
    monkeypatch.setattr(startup, "LEAKS_FILE", f)
    caplog.set_level(logging.WARNING)
    startup.enforce_startup("bot", settings("local", LEAKED_TOKEN))
    assert "accepted risk" in caplog.text and LEAKED_TOKEN not in caplog.text


def test_recorded_file_is_valid_and_holds_no_secret_values():
    data = startup.load_leaks()
    assert data["incidents"], "incident 2026-11-28 must stay recorded until rotation"
    for inc in data["incidents"]:
        for prints in inc["fingerprints"].values():
            assert all(len(p) == 16 and int(p, 16) >= 0 for p in prints)


def test_missing_registry_fails_closed_in_production(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, "LEAKS_FILE", tmp_path / "missing.json")
    with pytest.raises(SystemExit) as e:
        startup.enforce_startup("bot", settings("production", "999:CLEAN_" + "z" * 30))
    assert "leak registry missing" in str(e.value)
