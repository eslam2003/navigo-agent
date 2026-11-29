"""Real end-to-end: coordinator + LangGraph + Playwright against the running mock_site."""

import httpx
import pytest

from app.adapters.mock_playwright import MockSitePlaywrightAdapter
from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.conversation import ConversationStore
from app.agent.graph import GraphDeps
from app.agent.intent import BookingIntent
from app.agent.requests import BookingLedger, RequestStore
from app.agent.runner import BookingRunner
from app.bot.booking import BookingCoordinator, callback_data
from mock_site.state import STATE
from tests.mock_server import running_mock_site
from tests.test_booking_flow import FakeNotifier

pytestmark = pytest.mark.browser
ADMIN = {"X-Admin-Token": "admin"}


async def test_chat_to_real_booking_on_mock_site(tmp_path):
    STATE.reset()
    with running_mock_site() as url:
        sessions = SessionStore(tmp_path)
        registry = AdapterRegistry(
            sessions, lambda site, st: MockSitePlaywrightAdapter(url, storage_state=st)
        )
        runner = BookingRunner(GraphDeps(registry, BookingLedger()))
        notifier = FakeNotifier()
        coord = BookingCoordinator(runner, registry, RequestStore(), ConversationStore(), notifier)

        intent = BookingIntent(action="book", service="passport", date_flexible=True, language="ar")
        req = await coord.start_request(7, 7, intent, "Demo User", "ar")
        await coord.handle_login_input(7, 7, 1, "demo")
        await coord.handle_login_input(7, 7, 2, "demo123")
        otp = httpx.get(f"{url}/admin/otp/demo", headers=ADMIN).json()["otp"]
        await coord.handle_login_input(7, 7, 3, otp)  # the user types the SMS code
        assert notifier.last()["text"].startswith("لقيت ميعاد")

        await coord.on_button(7, 7, callback_data(req.task_id, "confirm"), "ar")
        assert notifier.last()["text"].startswith("تم الحجز ✅")
        bookings = httpx.get(f"{url}/admin/bookings", headers=ADMIN).json()
        assert len(bookings) == 1 and bookings[0]["name"] == "Demo User"
        assert bookings[0]["ref"] in notifier.last()["text"]
        assert sessions.load(7, "mock")  # encrypted session saved for next time
