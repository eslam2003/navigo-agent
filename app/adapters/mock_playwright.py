"""Deterministic Playwright adapter for mock_site (stable data-testid selectors)."""

import logging
from datetime import datetime

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from app.adapters.base import (
    AdapterError,
    AuthError,
    BookingResult,
    LoginStatus,
    NeedsUserInput,
    PaymentConfirmationRequired,
    SessionExpired,
    SiteAdapter,
    SlotInfo,
    SlotUnavailable,
    ensure_allowed,
    parse_money,
)
from app.adapters.remote_browser import RemoteBrowser, remote_enabled
from app.core.config import get_settings

log = logging.getLogger(__name__)
TIMEOUT_MS = 15_000


class MockSitePlaywrightAdapter(SiteAdapter):
    site_key = "mock"

    def __init__(self, base_url: str | None = None, storage_state: dict | None = None):
        self.base_url = (base_url or get_settings().mock_site_url).rstrip("/")
        ensure_allowed(self.base_url)
        self._storage_state = storage_state
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None
        self._remote: RemoteBrowser | None = None

    # ------------------------------------------------------------ lifecycle

    async def _ensure_page(self) -> Page:
        if self._page is None:
            self._pw = await async_playwright().start()
            if remote_enabled():  # isolated container: fresh browser per run, CDP via launcher
                self._remote = RemoteBrowser()
                self._browser = await self._pw.chromium.connect_over_cdp(
                    await self._remote.acquire()
                )
            else:
                self._browser = await self._pw.chromium.launch(
                    headless=get_settings().browser_headless
                )
            self._ctx = await self._browser.new_context(storage_state=self._storage_state)
            self._ctx.set_default_timeout(TIMEOUT_MS)
            self._page = await self._ctx.new_page()
        return self._page

    async def _goto(self, path: str) -> Page:
        page = await self._ensure_page()
        url = self.base_url + path
        ensure_allowed(url)
        await page.goto(url)
        return page

    async def close(self) -> None:
        for obj in (self._ctx, self._browser):
            if obj is not None:
                await obj.close()
        if self._pw is not None:
            await self._pw.stop()
        if self._remote is not None:
            await self._remote.release()
        self._pw = self._browser = self._ctx = self._page = self._remote = None

    async def export_state(self) -> dict:
        if self._ctx is None:
            return self._storage_state or {}
        return await self._ctx.storage_state()

    # ------------------------------------------------------------ auth

    async def _is_logged_in(self, page: Page) -> bool:
        return await page.get_by_test_id("current-user").count() > 0

    async def check_session(self) -> bool:
        page = await self._goto("/services")
        return await self._is_logged_in(page)

    async def login(
        self, username: str, password: str, captcha_answer: str | None = None
    ) -> LoginStatus:
        page = await self._goto("/login")
        captcha = page.get_by_test_id("captcha")
        if await captcha.count():
            if not captcha_answer:
                # Never solve CAPTCHAs: hand a screenshot to the human and wait.
                shot = await captcha.screenshot()
                raise NeedsUserInput("captcha", await captcha.inner_text(), shot)
            await page.get_by_test_id("captcha-input").fill(captcha_answer)
        await page.get_by_test_id("username").fill(username)
        await page.get_by_test_id("password").fill(password)
        await page.get_by_test_id("login-submit").click()
        await page.wait_for_load_state()
        if await page.get_by_test_id("otp-input").count():
            return LoginStatus.OTP_REQUIRED
        if await self._is_logged_in(page):
            return LoginStatus.LOGGED_IN
        err = page.get_by_test_id("error")
        msg = await err.inner_text() if await err.count() else "login failed"
        if "captcha" in msg.lower():
            raise NeedsUserInput("captcha", msg)
        raise AuthError(msg)

    async def submit_otp(self, code: str) -> None:
        page = await self._ensure_page()
        if not await page.get_by_test_id("otp-input").count():
            raise AdapterError("not on the OTP page")
        await page.get_by_test_id("otp-input").fill(code.strip())
        await page.get_by_test_id("otp-submit").click()
        await page.wait_for_load_state()
        if not await self._is_logged_in(page):
            raise AuthError("wrong OTP")

    # ------------------------------------------------------------ slots & booking

    async def list_slots(self, service: str) -> list[SlotInfo]:
        page = await self._goto(f"/services/{service}/slots")
        if not await self._is_logged_in(page):
            raise SessionExpired("not logged in")
        rows = page.get_by_test_id("slot")
        slots = []
        for i in range(await rows.count()):
            row = rows.nth(i)
            sid = await row.get_attribute("data-slot-id")
            start = datetime.fromisoformat(await row.get_attribute("data-start"))
            slots.append(SlotInfo(id=sid, service=service, start=start))
        return sorted(slots, key=lambda s: s.start)

    async def book(
        self, slot: SlotInfo, full_name: str, payment_confirmed: bool = False
    ) -> BookingResult:
        page = await self._goto(f"/book/{slot.id}")
        if not await page.get_by_test_id("book-form").count():
            if await page.get_by_test_id("login-form").count():
                raise SessionExpired("not logged in")
            raise SlotUnavailable(slot.id)
        pay = page.get_by_test_id("confirm-payment")
        paid = False
        if await pay.count():
            if not payment_confirmed:
                label = await page.locator("label", has=pay).inner_text()
                raise PaymentConfirmationRequired(*parse_money(label))
            await pay.check()
            paid = True
        await page.get_by_test_id("full-name").fill(full_name)
        await page.get_by_test_id("book-submit").click()
        await page.wait_for_load_state()
        ref = page.get_by_test_id("booking-ref")
        if not await ref.count():
            err = page.get_by_test_id("error")
            msg = await err.inner_text() if await err.count() else "booking failed"
            if "no longer available" in msg:
                raise SlotUnavailable(slot.id)
            raise AdapterError(msg)
        return BookingResult(ref=(await ref.inner_text()).strip(), slot=slot, paid=paid)
