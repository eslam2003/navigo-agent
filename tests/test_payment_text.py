import pytest

from app.adapters.base import parse_money
from app.bot.texts import payment_question


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("I confirm paying 150 EGP", ("150", "EGP")),
        ("I confirm paying 1,250.50 EGP", ("1250.50", "EGP")),
        ("Fee: $20", ("20", "USD")),
        ("الرسوم 300 جنيه", ("300", "EGP")),
        ("رسوم 75 ريال", ("75", "SAR")),
        ("Pay now", (None, None)),
    ],
)
def test_parse_money(raw, expected):
    assert parse_money(raw) == expected


def test_payment_question_localized_and_never_raw():
    ar = payment_question("150", "EGP", "ar")
    assert ar.startswith("⚠️ الخدمة دي ليها رسوم 150 جنيه. توافق على الدفع؟")
    en = payment_question("150", "EGP", "en")
    assert "150 EGP" in en and "I confirm" not in en
    assert "?" not in payment_question(None, None, "ar").split("\n")[0][:-1]
    # anything that isn't a parsed number falls back to the generic question
    assert "I confirm" not in payment_question("I confirm paying 150 EGP", None, "ar")
