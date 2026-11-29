import httpx
import pytest

from app.adapters.base import (
    AuthError,
    LoginStatus,
    NeedsUserInput,
    PaymentConfirmationRequired,
    SiteNotAllowed,
    SlotUnavailable,
)
from app.adapters.mock_playwright import MockSitePlaywrightAdapter
from app.adapters.session_store import SessionStore
from mock_site.state import STATE
from tests.mock_server import ADMIN, running_mock_site

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site():
    with running_mock_site() as url:
        yield url


@pytest.fixture(autouse=True)
def reset():
    STATE.reset()


def otp(site, user="demo"):
    return httpx.get(f"{site}/admin/otp/{user}", headers=ADMIN).json()["otp"]


async def login(adapter, site):
    assert await adapter.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
    await adapter.submit_otp(otp(site))  # in production the user types this in Telegram
    assert await adapter.check_session()


def test_refuses_unapproved_host():
    with pytest.raises(SiteNotAllowed):
        MockSitePlaywrightAdapter("https://nusuk.sa")


async def test_login_list_book_and_encrypted_session_restore(site, tmp_path):
    store = SessionStore(tmp_path)
    async with MockSitePlaywrightAdapter(site) as a:
        assert not await a.check_session()
        await login(a, site)
        slots = await a.list_slots("passport")
        assert len(slots) == 3 and slots[0].start <= slots[1].start
        store.save(42, "mock", await a.export_state())

    raw = next(tmp_path.iterdir()).read_bytes()
    assert b"mb_session" not in raw  # cookie name not visible: file is encrypted

    async with MockSitePlaywrightAdapter(site, storage_state=store.load(42, "mock")) as b:
        assert await b.check_session()  # restored without password or OTP
        result = await b.book(slots[0], "Demo User")
        assert result.ref.startswith("MB-")
        with pytest.raises(SlotUnavailable):
            await b.book(slots[0], "Demo User")


async def test_wrong_password_and_wrong_otp(site):
    async with MockSitePlaywrightAdapter(site) as a:
        with pytest.raises(AuthError):
            await a.login("demo", "bad")
        assert await a.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
        with pytest.raises(AuthError):
            await a.submit_otp("999999x")


async def test_captcha_pauses_for_user(site):
    httpx.post(f"{site}/admin/captcha", params={"enabled": True}, headers=ADMIN)
    async with MockSitePlaywrightAdapter(site) as a:
        with pytest.raises(NeedsUserInput) as ei:
            await a.login("demo", "demo123")
        assert ei.value.kind == "captcha" and ei.value.screenshot
        # the human's answer, relayed from Telegram
        assert await a.login("demo", "demo123", captcha_answer="human") is LoginStatus.OTP_REQUIRED


async def test_paid_service_requires_confirmation(site):
    httpx.post(f"{site}/admin/slots", headers=ADMIN, json={"service": "visa", "in_minutes": 90})
    async with MockSitePlaywrightAdapter(site) as a:
        await login(a, site)
        [slot] = await a.list_slots("visa")
        with pytest.raises(PaymentConfirmationRequired) as ei:
            await a.book(slot, "Demo")
        assert (ei.value.amount, ei.value.currency) == ("150", "EGP")
        r = await a.book(slot, "Demo", payment_confirmed=True)
        assert r.paid


async def test_expired_session_detected(site, tmp_path):
    async with MockSitePlaywrightAdapter(site) as a:
        await login(a, site)
        state = await a.export_state()
    httpx.post(f"{site}/admin/expire-sessions", headers=ADMIN)
    async with MockSitePlaywrightAdapter(site, storage_state=state) as b:
        assert not await b.check_session()


def test_session_store_tampered_file_is_dropped(tmp_path):
    store = SessionStore(tmp_path)
    store.save(1, "mock", {"cookies": []})
    path = next(tmp_path.iterdir())
    path.write_bytes(b"garbage")
    assert store.load(1, "mock") is None and not path.exists()
