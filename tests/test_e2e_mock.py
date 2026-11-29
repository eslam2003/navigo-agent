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
from tests.mock_server import ADMIN, running_mock_site
from tests.test_booking_flow import FakeNotifier

pytestmark = pytest.mark.browser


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

        await coord.on_button(7, 7, callback_data(req.id, "confirm"), "ar")
        assert notifier.last()["text"].startswith("تم الحجز ✅")
        bookings = httpx.get(f"{url}/admin/bookings", headers=ADMIN).json()
        assert len(bookings) == 1 and bookings[0]["name"] == "Demo User"
        assert bookings[0]["ref"] in notifier.last()["text"]
        assert sessions.load(7, "mock")  # encrypted session saved for next time


async def test_monitoring_detects_slot_added_by_admin(tmp_path):
    from app.workers.events import EventQueue
    from app.workers.monitor import MonitorService

    STATE.reset(seed_slots=False)
    with running_mock_site() as url:
        sessions = SessionStore(tmp_path)
        # the user logged in once (OTP from the admin API); only the encrypted session is kept
        async with MockSitePlaywrightAdapter(url) as a:
            await a.login("demo", "demo123")
            otp = httpx.get(f"{url}/admin/otp/demo", headers=ADMIN).json()["otp"]
            await a.submit_otp(otp)
            sessions.save(7, "mock", await a.export_state())

        store, events, now = RequestStore(), EventQueue(), [1000.0]
        intent = BookingIntent(action="book", service="visa", date_flexible=True,
                               monitor_if_none=True)  # fmt: skip
        req, _ = store.create_or_get(7, intent, chat_id=7)
        store.update(req.id, status="monitoring_pending")
        svc = MonitorService(
            store, events, lambda site, st: MockSitePlaywrightAdapter(url, storage_state=st),
            sessions, interval=30, clock=lambda: now[0],
        )  # fmt: skip

        assert (await svc.run_due())["checked"] == 1 and events.items == []
        httpx.post(f"{url}/admin/slots?service=visa&in_minutes=120", headers=ADMIN)
        now[0] += 37  # past interval + max jitter
        counts = await svc.run_due()
        assert counts["slot_found"] == 1
        assert events.items[0]["type"] == "slot_found"
        assert httpx.get(f"{url}/admin/bookings", headers=ADMIN).json() == []  # never books
