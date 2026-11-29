"""Phase 5: monitoring worker, shared Redis store, worker->bot events."""

import asyncio
import random

import fakeredis
import pytest

from app.adapters.session_store import SessionStore
from app.agent.intent import BookingIntent
from app.agent.requests import RedisRequestStore, RequestStore
from app.bot.booking import BookingCoordinator
from app.bot.texts import T
from app.core.config import Settings
from app.workers.events import EventQueue, RedisEventQueue, consume_events
from app.workers.monitor import MonitorService, next_delay
from tests.fakes import FakeAdapter, FakeSite

AR = T["ar"]
INTERVAL = 30.0


def intent(**kw):
    return BookingIntent(**{"action": "book", "service": "passport", "date_flexible": True,
                            "monitor_if_none": True, "language": "ar", **kw})  # fmt: skip


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    site = FakeSite({"passport": []})
    store = RequestStore()
    events = EventQueue()
    sessions = SessionStore(tmp_path)
    clock = Clock()
    created = []

    def factory(s, st):
        a = FakeAdapter(site, st)
        created.append(a)
        return a

    svc = MonitorService(
        store, events, factory, sessions, interval=INTERVAL, jitter_ratio=0.2,
        max_backoff=600, clock=clock, rng=random.Random(1),
    )  # fmt: skip
    sessions.save(1, "mock", {"ok": True})
    req, _ = store.create_or_get(1, intent(), chat_id=11, lang="ar", full_name="Demo")
    store.update(req.id, status="monitoring_pending")
    return site, store, events, svc, clock, created, req, sessions


# ---------------------------------------------------------------- scheduling rules


def test_next_delay_respects_min_interval_jitter_and_backoff():
    rng = random.Random(0)
    for _ in range(200):
        d = next_delay(30, 0, 0.2, 600, rng)
        assert 30 <= d <= 36
    assert 60 <= next_delay(30, 1, 0.2, 600, rng) <= 72
    assert 120 <= next_delay(30, 2, 0.2, 600, rng) <= 144
    assert 600 <= next_delay(30, 10, 0.2, 600, rng) <= 720  # capped


@pytest.mark.parametrize(
    ("env_name", "configured", "effective"),
    [("local", 30, 30), ("local", 3, 10), ("production", 30, 300), ("production", 900, 900)],
)
def test_effective_interval_floor(env_name, configured, effective):
    s = Settings(_env_file=None, app_env=env_name, monitor_min_interval_seconds=configured)
    assert s.monitor_interval_seconds == effective


# ---------------------------------------------------------------- monitor service


async def test_pending_request_is_picked_up_and_rescheduled(env):
    site, store, events, svc, clock, created, req, _ = env
    counts = await svc.run_due()
    assert counts["checked"] == 1 and events.items == []
    r = store.get(req.id)
    assert r.status == "monitoring"
    assert INTERVAL <= r.next_check_at - clock.t <= INTERVAL * 1.2
    assert created[-1].closed  # browser closed after each check


async def test_not_checked_again_before_interval(env):
    site, store, events, svc, clock, created, req, _ = env
    await svc.run_due()
    clock.t += INTERVAL - 1
    assert (await svc.run_due())["checked"] == 0
    assert len(created) == 1
    clock.t += INTERVAL * 0.2 + 2
    assert (await svc.run_due())["checked"] == 1


async def test_slot_appears_publishes_event_and_hands_over(env):
    site, store, events, svc, clock, created, req, _ = env
    await svc.run_due()
    site.add("passport", 3)  # admin adds a slot
    clock.t += INTERVAL * 1.3
    counts = await svc.run_due()
    assert counts["slot_found"] == 1
    assert events.items == [
        {"type": "slot_found", "request_id": req.id, "slot": events.items[0]["slot"]}
    ]
    assert events.items[0]["slot"]["id"] == "passport-3"
    assert store.get(req.id).status == "searching"  # the bot takes it from here
    assert site.book_calls == 0  # the worker never books


async def test_slot_outside_window_is_ignored(env):
    site, store, events, svc, clock, created, req, _ = env
    from datetime import date

    store.update(req.id, intent=intent(date_flexible=False, earliest=date(2027, 1, 1)))
    site.add("passport", 3)  # 2026-12-01: before the window
    await svc.run_due()
    assert events.items == []


async def test_missing_or_expired_session_asks_for_login(env):
    site, store, events, svc, clock, created, req, sessions = env
    sessions.delete(1, "mock")
    await svc.run_due()
    assert events.items == [{"type": "login_needed", "request_id": req.id}]
    assert store.get(req.id).status == "awaiting_login"


async def test_errors_back_off(env):
    site, store, events, svc, clock, created, req, _ = env

    def boom(s, st):
        raise_on = FakeAdapter(site, st)

        async def list_slots(service):
            raise TimeoutError("site down")

        raise_on.list_slots = list_slots
        return raise_on

    svc.adapter_factory = boom
    await svc.run_due()
    r = store.get(req.id)
    assert r.failures == 1 and r.next_check_at - clock.t >= 2 * INTERVAL
    clock.t = r.next_check_at
    await svc.run_due()
    r = store.get(req.id)
    assert r.failures == 2 and r.next_check_at - clock.t >= 4 * INTERVAL
    assert r.status == "monitoring" and events.items == []


async def test_cancel_during_check_wins(env):
    site, store, events, svc, clock, created, req, _ = env
    site.add("passport", 3)
    original = svc.adapter_factory

    def cancelling(s, st):
        store.update(req.id, status="cancelled")  # user hits /cancel mid-check
        return original(s, st)

    svc.adapter_factory = cancelling
    await svc.run_due()
    assert events.items == [] and store.get(req.id).status == "cancelled"


async def test_cancelled_and_booked_requests_are_not_monitored(env):
    site, store, events, svc, clock, created, req, _ = env
    store.update(req.id, status="cancelled")
    assert (await svc.run_due())["checked"] == 0
    store.update(req.id, status="booked", next_check_at=None)
    clock.t += 10 * INTERVAL
    assert (await svc.run_due())["checked"] == 0 and svc.due() == []


# ---------------------------------------------------------------- shared Redis store


def test_redis_store_shared_between_two_clients():
    server = fakeredis.FakeServer()
    bot_store = RedisRequestStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    worker_store = RedisRequestStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    req, created = bot_store.create_or_get(1, intent(), chat_id=5, lang="en", full_name="X")
    again, created2 = worker_store.create_or_get(1, intent())
    assert created and not created2 and again.id == req.id
    worker_store.update(req.id, status="monitoring", next_check_at=123.0)
    got = bot_store.get(req.id)
    assert got.status == "monitoring" and got.next_check_at == 123.0
    assert got.intent == req.intent and got.chat_id == 5 and got.lang == "en"
    assert bot_store.update_if(req.id, {"monitoring_pending"}, status="x") is None
    assert [r.id for r in worker_store.with_status("monitoring")] == [req.id]


async def test_events_flow_from_worker_to_bot_consumer():
    server = fakeredis.FakeServer()
    q = RedisEventQueue(fakeredis.FakeRedis(server=server, decode_responses=True))
    q.publish({"type": "slot_found", "request_id": "abc"})
    received = []
    stop = asyncio.Event()

    async def handler(ev):
        received.append(ev)
        stop.set()

    aredis = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    await asyncio.wait_for(consume_events(aredis, handler, stop=stop), timeout=5)
    assert received == [{"type": "slot_found", "request_id": "abc"}]


# ---------------------------------------------------------------- bot reacts to events


@pytest.fixture
def bot(env, tmp_path):
    from app.adapters.registry import AdapterRegistry
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.requests import BookingLedger
    from app.agent.runner import BookingRunner
    from tests.test_booking_flow import FakeNotifier

    site, store, events, svc, clock, created, req, sessions = env
    registry = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
    notifier = FakeNotifier()
    coord = BookingCoordinator(
        BookingRunner(GraphDeps(registry, BookingLedger())), registry, store,
        ConversationStore(), notifier,
    )  # fmt: skip
    return coord, notifier


async def test_slot_found_event_offers_slot_and_books(env, bot):
    from app.bot.booking import callback_data

    site, store, events, svc, clock, created, req, _ = env
    coord, notifier = bot
    await svc.run_due()
    site.add("passport", 3)
    clock.t += INTERVAL * 1.3
    await svc.run_due()
    await coord.handle_event(events.items[-1])
    assert notifier.texts[0].startswith("🔔 ظهر ميعاد جديد لطلب تجديد جواز السفر")
    offer = notifier.last()
    assert offer["text"].startswith("لقيت ميعاد") and offer["buttons"]
    r = store.get(req.id)
    assert r.status == "awaiting_confirmation" and r.run == 1
    await coord.on_button(1, 11, callback_data(req.id, "confirm"), "ar")
    assert notifier.last()["text"].startswith("تم الحجز ✅") and site.book_calls == 1


async def test_booked_request_leaves_monitoring_and_shows_as_booked(env, bot):
    from datetime import timedelta

    from app.bot.booking import callback_data
    from tests.fakes import BASE

    site, store, events, svc, clock, created, req, _ = env
    coord, notifier = bot
    # another monitored request for the same service, but a later window (stays monitoring),
    # and one for a different service
    later = (BASE + timedelta(days=60)).date()
    other, _ = store.create_or_get(
        1, intent(date_flexible=False, earliest=later), chat_id=11, lang="ar"
    )
    store.update(other.id, status="monitoring_pending")
    visa, _ = store.create_or_get(1, intent(service="visa"), chat_id=11, lang="ar")
    store.update(visa.id, status="monitoring_pending")
    await svc.run_due()

    site.add("passport", 3)
    clock.t += INTERVAL * 1.3
    await svc.run_due()
    assert [e["request_id"] for e in events.items] == [req.id]
    await coord.handle_event(events.items[-1])
    await coord.on_button(1, 11, callback_data(req.id, "confirm"), "ar")

    b = store.get(req.id)
    assert b.status == "booked" and b.booking_ref and b.booked_at and b.booked_slot
    assert store.get(other.id).status == "superseded"
    assert notifier.last()["text"] == AR["monitor_superseded"].format(service="تجديد جواز السفر")
    assert store.get(visa.id).status == "monitoring"  # other services are untouched

    # never checked again, however long we wait
    clock.t += 100 * INTERVAL
    assert {r.id for r in svc.due()} == {visa.id}

    # /status lists it under "booked" with its reference, not under active requests
    status = coord.status_text(1, "ar")
    active_part, booked_part = status.split(AR["status_booked_head"])
    assert "تجديد جواز السفر" not in active_part  # only the visa request is still active
    assert "تجديد جواز السفر" in booked_part and b.booking_ref in booked_part
    assert "Booked in the last 24 hours" in coord.status_text(1, "en")


async def test_slot_gone_before_bot_acts_goes_back_to_monitoring(env, bot):
    site, store, events, svc, clock, created, req, _ = env
    coord, notifier = bot
    site.add("passport", 3)
    await svc.run_due()
    site.booked["passport-3"] = "someone-else"  # taken before the user saw it
    await coord.handle_event(events.items[-1])
    assert notifier.last()["text"] == AR["monitoring_saved_auto"]
    assert store.get(req.id).status == "monitoring_pending"
    clock.t += 1
    assert (await svc.run_due())["checked"] == 1  # monitoring resumes automatically


async def test_login_needed_event_starts_chat_login(env, bot):
    site, store, events, svc, clock, created, req, sessions = env
    coord, notifier = bot
    sessions.delete(1, "mock")
    await svc.run_due()
    await coord.handle_event(events.items[-1])
    assert notifier.texts[0].startswith("⚠️ الدخول بتاعك على MockBook خلص")
    assert coord.has_login(1)


async def test_stale_event_after_cancel_is_ignored(env, bot):
    site, store, events, svc, clock, created, req, _ = env
    coord, notifier = bot
    site.add("passport", 3)
    await svc.run_due()
    store.update(req.id, status="cancelled")
    await coord.handle_event(events.items[-1])
    assert notifier.sent == []


# ---------------------------------------------------------------- celery task


def test_scan_task_runs_and_skips_when_locked(monkeypatch):
    from app.workers import tasks

    server = fakeredis.FakeServer()
    fr = fakeredis.FakeRedis(server=server, decode_responses=True)
    monkeypatch.setattr(tasks, "redis_client", lambda: fr)

    class Svc:
        calls = 0

        async def run_due(self):
            Svc.calls += 1
            return {"checked": 0}

    monkeypatch.setattr(tasks, "build_monitor", lambda: Svc())
    assert tasks.scan_monitoring() == {"checked": 0}
    lock = fr.lock(tasks.SCAN_LOCK, timeout=60)
    assert lock.acquire(blocking=False)
    assert tasks.scan_monitoring() == {"skipped": True}
    assert Svc.calls == 1
