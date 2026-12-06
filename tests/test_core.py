import logging

import pytest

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


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("login password=Sup3rS3cret! user=demo", "Sup3rS3cret!"),
        ('{"password": "Sup3rS3cret!", "user": "demo"}', "Sup3rS3cret!"),
        ("MOCK OTP for demo: 149442", "149442"),
        ("your one-time code is 8812", "8812"),
        ("otp=553311&next=/", "553311"),
        ("Cookie: mb_session=Zx9_abcDEFghiJKL123", "Zx9_abcDEFghiJKL123"),
        ("set-cookie: mb_session=Zx9_abcDEFghiJKL123; Path=/", "Zx9_abcDEFghiJKL123"),
        ('{"name": "mb_session", "value": "Zx9_abcDEFghiJKL123"}', "Zx9_abcDEFghiJKL123"),
        ("blob gAAAAABnFakeFernetTokenFakeFernetToken1234567890", "FakeFernetToken"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnop"),
        ("captcha_answer=XK7Q2 sent", "XK7Q2"),
        ("duffel token duffel_test_abc123DEF456ghi789 used", "duffel_test_abc123DEF456ghi789"),
        ("leaked duffel_live_SECRETtoken0123456789 here", "duffel_live_SECRETtoken0123456789"),
    ],
)
def test_redact_sensitive_values(raw, secret):
    assert secret not in redact(raw)


@pytest.mark.parametrize(
    "plain",
    [
        "HTTP status code 200 for request 008bc8a3",
        "monitor scan: {'checked': 1, 'slot_found': 0}",
        "starting polling (env=local, monitor interval=30s) on port 8001",
        "booking_done ref=MB-74CC19 user=123456789",
    ],
)
def test_redaction_keeps_ordinary_log_lines(plain):
    assert redact(plain) == plain


def test_celery_handlers_get_the_redaction_filter():
    from app.workers.celery_app import _redact_celery_logs

    logger = logging.getLogger("celery-test")
    handler = logging.StreamHandler()
    logger.handlers[:] = [handler]
    _redact_celery_logs(logger=logger)
    assert any(isinstance(f, RedactingFilter) for f in handler.filters)
