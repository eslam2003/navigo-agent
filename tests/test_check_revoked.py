"""scripts/check_revoked.py: old secret must be rejected, current must work; nothing echoed."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "check_revoked", Path(__file__).resolve().parents[1] / "scripts" / "check_revoked.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

OLD = "111111:OLD_TOKEN_NOT_REAL_xxxxxxxxxxxxxxxxxxxxxxxxx"


@pytest.mark.parametrize(
    ("old_code", "cur_code", "exit_code"),
    [(401, 200, 0), (200, 200, 1), (401, 401, 1)],
)
def test_telegram_revocation_check(monkeypatch, capsys, old_code, cur_code, exit_code):
    def status(token):
        return old_code if token == OLD else cur_code

    monkeypatch.setitem(mod.CHECKS, "telegram", (status, *mod.CHECKS["telegram"][1:]))
    monkeypatch.setattr(mod.getpass, "getpass", lambda prompt: OLD)
    assert mod.main(["x", "telegram"]) == exit_code
    out = capsys.readouterr().out
    assert OLD not in out and "TEST_TOKEN" not in out  # never echoes a secret
    assert ("REVOKED" in out) == (old_code == 401)
