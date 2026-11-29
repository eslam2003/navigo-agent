"""End-to-end chat flow through BookingCoordinator with a fake site and a fake Telegram."""

import logging

import pytest

from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.conversation import ConversationStore
from app.agent.credentials import (
    ChatCredentialProvider,
    InteractiveLoginProvider,
    LoginContext,
    ProviderNotAllowed,
    provider_for,
)
from app.agent.graph import GraphDeps
from app.agent.intent import BookingIntent
from app.agent.requests import BookingLedger, RequestStore
from app.agent.runner import BookingRunner
from app.bot.booking import BookingCoordinator, callback_data
from app.bot.texts import T
from tests.fakes import FakeAdapter, FakeSite

AR = T["ar"]
PASSWORD = "demo123"


class FakeNotifier:
    def __init__(self, can_delete=True):
        self.sent: list[dict] = []
        self.deleted: list[int] = []
        self.can_delete = can_delete
        self._next = 100

    async def send(self, chat_id, text, buttons=None):
        self._next += 1
        self.sent.append({"id": self._next, "text": text, "buttons": buttons})
        return self._next

    async def send_photo(self, chat_id, photo, caption):
        return await self.send(chat_id, caption)

    async def delete(self, chat_id, message_id):
        if not self.can_delete:
            return False
        self.deleted.append(message_id)
        return True

    @property
    def texts(self):
        return [m["text"] for m in self.sent]

    def last(self):
        return self.sent[-1]


@pytest.fixture
def make(tmp_path):
    def _make(can_delete=True, slots=None):
        site = FakeSite(slots or {"passport": [2, 5], "visa": [4]})
        sessions = SessionStore(tmp_path)
        registry = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
        runner = BookingRunner(GraphDeps(registry, BookingLedger()))
        notifier = FakeNotifier(can_delete)
        coord = BookingCoordinator(runner, registry, RequestStore(), ConversationStore(), notifier)
        return coord, notifier, site, sessions

    return _make


def intent(**kw):
    return BookingIntent(**{"action": "book", "service": "passport", "date_flexible": True,
                            "language": "ar", **kw})  # fmt: skip


async def do_login(coord, notifier, user=1, password=PASSWORD, msg_id=50):
    assert notifier.last()["text"].startswith("محتاج أسجّل دخول")
    await coord.handle_login_input(user, 1, msg_id, "demo")
    pw_prompt = notifier.last()["id"]
    assert notifier.last()["text"] == AR["ask_password"]
    await coord.handle_login_input(user, 1, msg_id + 1, password)
    return pw_prompt


async def test_full_chat_login_and_booking(make, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    coord, notifier, site, sessions = make()
    req = await coord.start_request(1, 1, intent(), "Demo User", "ar")
    assert AR["test_mode_warning"] in notifier.texts  # warned once
    pw_prompt = await do_login(coord, notifier)
    # password message AND the bot's password prompt were deleted
    assert 51 in notifier.deleted and pw_prompt in notifier.deleted
    assert notifier.last()["text"] == AR["ask_otp"]
    await coord.handle_login_input(1, 1, 52, "123456")
    assert AR["login_ok"] in notifier.texts
    offer = notifier.last()
    assert offer["text"].startswith("لقيت ميعاد") and offer["buttons"]
    assert coord.requests.get(req.id).status == "awaiting_confirmation"

    await coord.on_button(1, 1, callback_data(req.task_id, "confirm"), "ar")
    assert notifier.last()["text"].startswith("تم الحجز ✅")
    assert coord.requests.get(req.id).status == "booked"
    assert site.book_calls == 1

    # the password never appears in logs, sent messages, or the persisted session
    assert PASSWORD not in caplog.text
    assert all(PASSWORD not in t for t in notifier.texts)
    for f in tmp_path.iterdir():
        assert PASSWORD.encode() not in f.read_bytes()
    assert sessions.load(1, "mock") == {"ok": True}  # only the (encrypted) session is stored


async def test_password_delete_failure_is_reported(make):
    coord, notifier, _, _ = make(can_delete=False)
    await coord.start_request(1, 1, intent(), "D", "ar")
    await do_login(coord, notifier)
    assert AR["delete_failed"] in notifier.texts


async def test_warning_shown_only_once(make):
    coord, notifier, _, sessions = make()
    await coord.start_request(1, 1, intent(), "D", "ar")
    await coord.cancel_all(1)
    sessions.delete(1, "mock")
    await coord.start_request(1, 1, intent(service="visa"), "D", "ar")
    assert notifier.texts.count(AR["test_mode_warning"]) == 1


async def test_wrong_password_then_success(make):
    coord, notifier, _, _ = make()
    await coord.start_request(1, 1, intent(), "D", "ar")
    await do_login(coord, notifier, password="nope")
    assert notifier.last()["text"] == AR["bad_credentials"]
    await coord.handle_login_input(1, 1, 60, "demo")
    await coord.handle_login_input(1, 1, 61, PASSWORD)
    assert notifier.last()["text"] == AR["ask_otp"]


async def test_session_reused_without_asking_again(make):
    coord, notifier, _, sessions = make()
    sessions.save(1, "mock", {"ok": True})
    await coord.start_request(1, 1, intent(), "D", "ar")
    assert not any(t.startswith("محتاج أسجّل دخول") for t in notifier.texts)
    assert notifier.last()["text"].startswith("لقيت ميعاد")


async def test_finalizing_same_request_twice_creates_one(make):
    coord, notifier, site, sessions = make()
    sessions.save(1, "mock", {"ok": True})
    r1 = await coord.start_request(1, 1, intent(), "D", "ar")
    r2 = await coord.start_request(1, 1, intent(), "D", "ar")
    assert r1.id == r2.id
    assert len(coord.requests.active(1)) == 1
    assert notifier.last()["text"].startswith("الطلب ده شغال بالفعل")
    # only one slot offer was sent
    assert sum(t.startswith("لقيت ميعاد") for t in notifier.texts) == 1


async def test_double_button_press_books_once(make):
    coord, notifier, site, sessions = make()
    sessions.save(1, "mock", {"ok": True})
    req = await coord.start_request(1, 1, intent(), "D", "ar")
    data = callback_data(req.task_id, "confirm")
    assert await coord.button_is_current(1, data)
    await coord.on_button(1, 1, data, "ar")
    assert not await coord.button_is_current(1, data)
    assert await coord.on_button(1, 1, data, "ar") == AR["btn_expired"]
    assert site.book_calls == 1


async def test_other_users_button_is_rejected(make):
    coord, notifier, site, sessions = make()
    sessions.save(1, "mock", {"ok": True})
    req = await coord.start_request(1, 1, intent(), "D", "ar")
    assert (
        await coord.on_button(2, 2, callback_data(req.task_id, "confirm"), "ar")
        == AR["btn_expired"]
    )
    assert site.book_calls == 0


async def test_paid_service_payment_buttons(make):
    coord, notifier, site, sessions = make()
    sessions.save(1, "mock", {"ok": True})
    req = await coord.start_request(1, 1, intent(service="visa"), "D", "ar")
    await coord.on_button(1, 1, callback_data(req.task_id, "confirm"), "ar")
    assert notifier.last()["text"].startswith("⚠️ الخدمة دي ليها رسوم 150 جنيه. توافق على الدفع؟")
    assert site.book_calls == 0
    await coord.on_button(1, 1, callback_data(req.task_id, "pay"), "ar")
    assert notifier.last()["text"].startswith("تم الحجز ✅") and site.book_calls == 1


async def test_no_slots_offers_monitoring_and_status_lists_it(make):
    coord, notifier, _, sessions = make(slots={"passport": []})
    sessions.save(1, "mock", {"ok": True})
    await coord.start_request(1, 1, intent(), "D", "ar")
    assert notifier.last()["text"] == AR["no_slots_offer"]
    ctx = coord.conversations.get(1)
    assert ctx.pending == "offer_monitor"
    await coord.mark_monitoring(1)
    status = coord.status_text(1, "ar")
    assert "تجديد جواز السفر" in status and "أقرب ميعاد متاح" in status
    assert AR["mon_pending"] in status and AR["st_monitoring_pending"] in status


async def test_monitor_if_none_saves_request(make):
    coord, notifier, _, sessions = make(slots={"passport": []})
    sessions.save(1, "mock", {"ok": True})
    req = await coord.start_request(1, 1, intent(monitor_if_none=True), "D", "ar")
    assert notifier.last()["text"] == AR["monitoring_saved_auto"]
    assert coord.requests.get(req.id).status == "monitoring_pending"
    assert "سجّلتك" not in notifier.last()["text"]


async def test_status_in_english_and_empty(make):
    coord, notifier, _, sessions = make()
    assert coord.status_text(1, "en") == T["en"]["status_empty"]
    sessions.save(1, "mock", {"ok": True})
    await coord.start_request(1, 1, intent(time_of_day="morning"), "D", "ar")
    s = coord.status_text(1, "en")
    assert "Passport Renewal" in s and "nearest available" in s and "(morning)" in s
    assert T["en"]["st_awaiting_confirmation"] in s


async def test_cancel_clears_login(make):
    coord, notifier, _, _ = make()
    await coord.start_request(1, 1, intent(), "D", "ar")
    assert coord.has_login(1)
    assert await coord.cancel_all(1) == 1
    assert not coord.has_login(1) and coord.requests.active(1) == []


# ---------------------------------------------------------------- provider rules


async def test_chat_provider_only_for_mock_site():
    p = ChatCredentialProvider()
    with pytest.raises(ProviderNotAllowed):
        await p.start(LoginContext(user_id=1, site="nusuk", adapter=None))  # type: ignore[arg-type]
    with pytest.raises(ProviderNotAllowed):
        await p.submit(LoginContext(user_id=1, site="real", adapter=None), "x")  # type: ignore[arg-type]
    assert isinstance(provider_for("mock"), ChatCredentialProvider)
    assert isinstance(provider_for("some_real_site"), InteractiveLoginProvider)


async def test_unapproved_provider_stops_flow(make):
    coord, notifier, _, _ = make()

    class Refusing(ChatCredentialProvider):
        allowed_sites = frozenset()

    coord.provider_factory = lambda site: Refusing()
    req = await coord.start_request(1, 1, intent(), "D", "ar")
    assert notifier.last()["text"] == AR["provider_not_allowed"]
    assert coord.requests.get(req.id).status == "failed" and not coord.has_login(1)


async def test_captcha_goes_to_user_then_password_asked_again(make):
    coord, notifier, site, _ = make()
    site.captcha = True
    await coord.start_request(1, 1, intent(), "D", "ar")
    await do_login(coord, notifier)
    assert notifier.last()["text"] == AR["ask_captcha"]
    await coord.handle_login_input(1, 1, 70, "human")  # the human solved it
    assert notifier.last()["text"] == AR["ask_password_again"]
    await coord.handle_login_input(1, 1, 71, PASSWORD)
    assert notifier.last()["text"] == AR["ask_otp"]
