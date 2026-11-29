"""scripts/gen_secret.py: writes secrets into an env file, prints names only."""

import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "gen_secret", Path(__file__).resolve().parents[1] / "scripts" / "gen_secret.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def run(monkeypatch, env, *args):
    monkeypatch.setattr(sys, "argv", ["gen_secret.py", "--env", str(env), *args])
    mod.main()


def test_generates_keeps_rotates_and_composes(monkeypatch, capsys, tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nAPP_ENV=local\nREDIS_PASSWORD=keepme\n", encoding="utf-8")
    run(monkeypatch, env, "POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD", "REDIS_PASSWORD")
    _, v = mod.read_env(env)
    assert v["REDIS_PASSWORD"] == "keepme"  # existing kept without --force
    assert (
        len(v["POSTGRES_PASSWORD"]) >= 40 and v["POSTGRES_PASSWORD"] != v["POSTGRES_APP_PASSWORD"]
    )

    run(monkeypatch, env, "REDIS_PASSWORD", "--force", "--compose-urls")
    _, v = mod.read_env(env)
    assert v["REDIS_PASSWORD"] != "keepme"
    assert v["REDIS_URL"] == f"redis://:{v['REDIS_PASSWORD']}@localhost:6379/0"
    assert v["DATABASE_URL"].startswith("postgresql+asyncpg://navigo_app:")
    assert "# comment" in env.read_text() and v["APP_ENV"] == "local"

    run(monkeypatch, env, "ENCRYPTION_KEYS", "--fernet")
    first = mod.read_env(env)[1]["ENCRYPTION_KEYS"]
    run(monkeypatch, env, "ENCRYPTION_KEYS", "--fernet", "--prepend")
    ring = mod.read_env(env)[1]["ENCRYPTION_KEYS"].split(",")
    assert len(ring) == 2 and ring[1] == first

    out = capsys.readouterr().out
    for value in mod.read_env(env)[1].values():
        if len(value) > 20:
            assert value not in out  # never prints a value
