import logging

from app.core.config import Settings
from app.core.logging import RedactingFilter, redact


def test_settings_secrets_are_masked():
    s = Settings(_env_file=None)
    assert "TEST_TOKEN" not in repr(s)
    assert "TEST_TOKEN" in s.telegram_bot_token.get_secret_value()


def test_redact_known_formats():
    raw = (
        "url=https://api.telegram.org/bot1111111111:FAKEfakeFAKEfakeFAKEfakeFAKEfake12345/getMe "
        "key=AQ.FakeKeyFakeKeyFakeKeyFakeKeyFakeKeyFakeKey12"
    )
    out = redact(raw)
    assert "FAKEfake" not in out
    assert "FakeKey" not in out


def test_logging_filter_redacts():
    rec = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "tok %s", ("1234567:" + "a" * 35,), None
    )
    RedactingFilter().filter(rec)
    assert "aaaa" not in rec.getMessage()
