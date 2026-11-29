"""LIVE browser-use run against mock_site with the real Gemini model (costs LLM calls).

Opt-in twice: RUN_LIVE=1 and RUN_BROWSER_USE_LIVE=1. Never runs by default.

    RUN_LIVE=1 RUN_BROWSER_USE_LIVE=1 .venv/Scripts/python.exe -m pytest -s \
        tests/test_browser_use_live.py

To spend calls only where the LLM matters, login + OTP are done by the deterministic Playwright
adapter (0 calls); browser-use then checks the session, lists slots and books a free slot.
Expected: ~6-9 model calls, hard cap BROWSER_USE_MAX_STEPS / BROWSER_USE_MAX_LLM_CALLS.
"""

import logging
import os

import pytest

from app.adapters.base import LoginStatus
from app.adapters.browser_use_adapter import BrowserUseAdapter
from app.adapters.mock_playwright import MockSitePlaywrightAdapter
from app.core.config import get_settings
from mock_site.state import STATE
from tests.mock_server import running_mock_site

pytestmark = [
    pytest.mark.live,
    pytest.mark.browser,
    pytest.mark.skipif(
        os.environ.get("RUN_BROWSER_USE_LIVE") != "1",
        reason="spends Gemini calls; set RUN_BROWSER_USE_LIVE=1 (and RUN_LIVE=1)",
    ),
]


async def test_live_browser_use_lists_and_books_on_mock_site(caplog):
    caplog.set_level(logging.INFO, logger="app.adapters.browser_use_adapter")
    s = get_settings()
    STATE.reset()
    with running_mock_site() as site:
        async with MockSitePlaywrightAdapter(site) as pw:
            assert await pw.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
            await pw.submit_otp(STATE.last_otp["demo"])  # in-process mock site
            state = await pw.export_state()

        a = BrowserUseAdapter(site, state, services={"passport": "Passport Renewal"})
        try:
            assert await a.check_session()
            slots = await a.list_slots("passport")
            expected = [x.id for x in STATE.free_slots("passport")]
            assert [x.id for x in slots] == expected
            result = await a.book(slots[0], "Demo User")
            booking = next(iter(STATE.bookings.values()))
            assert result.ref == booking.ref and booking.slot_id == slots[0].id
        finally:
            await a.close()
            print("\nBROWSER-USE LIVE RUN:", a.budget.summary(), "model:", s.browser_use_model)
        assert a.budget.calls <= s.browser_use_max_llm_calls
        assert a.budget.steps <= s.browser_use_max_steps
