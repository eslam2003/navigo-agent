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


def test_redact_credentials_in_connection_urls():
    out = redact(
        "broker redis://:S3cretRedisPw_xx@localhost:6379/0 "
        "db postgresql+asyncpg://navigo_app:S3cretPgPw_yy@localhost:5432/booking "
        "plain http://localhost:8001/login"
    )
    assert "S3cretRedisPw" not in out and "S3cretPgPw" not in out
    assert "redis://:***@localhost" in out and "navigo_app:***@localhost" in out
    assert "http://localhost:8001/login" in out  # URLs without credentials untouched


def test_settings_urls_are_secret():
    from app.core.config import Settings

    s = Settings(redis_url="redis://:pw123456@localhost:6379/0")
    assert "pw123456" not in repr(s) and "pw123456" not in str(s.redis_url)
