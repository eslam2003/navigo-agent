"""Security part 4: adapters attach to per-run browsers through the launcher's CDP proxy.

The launcher normally runs in the hardened browser container; here it runs in-process with a
real Chromium, so the proxy, auth, per-run isolation and cleanup are tested without Docker.
"""

import asyncio
import secrets

import httpx
import pytest

from app.adapters.base import LoginStatus
from app.adapters.browser_use_adapter import BrowserUseAdapter
from app.adapters.mock_playwright import MockSitePlaywrightAdapter
from app.browser_launcher.main import Launcher, serve
from app.core.config import get_settings
from mock_site.state import STATE
from tests.mock_server import free_port, running_mock_site

pytestmark = pytest.mark.browser
TOKEN = secrets.token_urlsafe(32)


@pytest.fixture(scope="module")
def site():
    with running_mock_site() as url:
        yield url


@pytest.fixture
async def launcher(monkeypatch, tmp_path):
    lc = Launcher(TOKEN, max_browsers=3, tmp_root=str(tmp_path))
    port = free_port()
    server = await serve(lc, "127.0.0.1", port)
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("BROWSER_LAUNCHER_URL", url)
    monkeypatch.setenv("BROWSER_LAUNCHER_TOKEN", TOKEN)
    get_settings.cache_clear()
    yield lc, url
    server.close()
    await lc.shutdown()
    get_settings.cache_clear()


async def test_control_api_requires_the_token(launcher):
    lc, url = launcher
    async with httpx.AsyncClient() as c:
        assert (await c.post(f"{url}/browsers")).status_code == 401
        bad = {"Authorization": "Bearer " + "x" * 40}
        assert (await c.post(f"{url}/browsers", headers=bad)).status_code == 401
        assert (await c.get(f"{url}/b/not-a-browser/json/version")).status_code == 404
        assert (await c.get(f"{url}/healthz")).json()["running"] == 0
    assert lc.browsers == {}


async def test_playwright_adapter_books_through_an_isolated_browser(launcher, site):
    lc, _ = launcher
    STATE.reset()
    async with MockSitePlaywrightAdapter(site) as a:
        assert await a.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
        assert len(lc.browsers) == 1  # Chromium lives in the launcher, not in this process
        await a.submit_otp(STATE.last_otp["demo"])
        slots = await a.list_slots("passport")
        result = await a.book(slots[0], "Demo User")
        assert result.ref in {b.ref for b in STATE.bookings.values()}
        state = await a.export_state()
    assert lc.browsers == {}  # released and deleted after the run

    # a second run gets a NEW browser: nothing from the first run leaks into it
    async with MockSitePlaywrightAdapter(site) as b:
        assert not await b.check_session()
    async with MockSitePlaywrightAdapter(site, storage_state=state) as c:
        assert await c.check_session()  # only with the (encrypted-at-rest) session we pass in
    assert lc.browsers == {}


async def test_two_runs_at_once_get_separate_browsers(launcher, site):
    lc, _ = launcher
    a, b = MockSitePlaywrightAdapter(site), MockSitePlaywrightAdapter(site)
    try:
        await asyncio.gather(a.check_session(), b.check_session())
        assert len(lc.browsers) == 2
    finally:
        await a.close()
        await b.close()
    assert lc.browsers == {}


async def test_browser_use_attaches_through_the_proxy(launcher, site):
    """browser-use + our network guard on a launcher browser (scripted model, no LLM)."""
    from tests.test_browser_use import ScriptedChat, done

    lc, _ = launcher
    STATE.reset()
    chat = ScriptedChat()
    chat.tasks.append([lambda s: done({"logged_in": "Sign in" not in s})])
    cookies = {"cookies": [{"name": "x", "value": "y", "domain": "127.0.0.1", "path": "/"}]}
    a = BrowserUseAdapter(site, cookies, llm=chat)
    try:
        assert await a.check_session() is False  # fake cookie: the site shows its login page
        assert len(lc.browsers) == 1 and a.budget.calls == 1
        page = await a._page()
        await page.evaluate("fetch('http://example.invalid/').catch(() => null)")
        await page.wait_for_timeout(300)
        assert "example.invalid" in a.blocked_requests  # the guard works on remote browsers
    finally:
        await a.close()
    assert lc.browsers == {}
