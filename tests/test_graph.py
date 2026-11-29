from datetime import date

import pytest

from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.graph import GraphDeps
from app.agent.intent import BookingIntent
from app.agent.requests import BookingLedger
from app.agent.runner import BookingRunner
from tests.fakes import FakeAdapter, FakeSite


@pytest.fixture
def env(tmp_path):
    site = FakeSite({"passport": [2, 5, 30], "visa": [4]})
    sessions = SessionStore(tmp_path)
    registry = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
    runner = BookingRunner(GraphDeps(registry, BookingLedger()))
    return site, sessions, registry, runner


def intent(**kw) -> BookingIntent:
    return BookingIntent(**{"action": "book", "service": "passport", "date_flexible": True, **kw})


async def login(registry, sessions, task_id, user_id=1):
    a = registry.peek(task_id)
    await a.login("demo", "demo123")
    await a.submit_otp("123456")
    sessions.save(user_id, "mock", await a.export_state())


async def test_login_then_confirm_then_book(env):
    site, sessions, registry, runner = env
    out = await runner.start("t1", 1, intent(), "Demo")
    assert out.waiting_for["type"] == "login_required"
    await login(registry, sessions, "t1")
    out = await runner.resume("t1", "session_ready", expect="login_required")
    assert out.waiting_for["type"] == "confirm_slot"
    assert out.waiting_for["slot"]["id"] == "passport-2"  # nearest first
    out = await runner.resume("t1", "confirm", expect="confirm_slot")
    assert out.status == "booked" and out.state["booking"]["ref"] == "MB-0001"
    assert site.book_calls == 1
    assert registry.peek("t1") is None  # browser closed at the end


async def test_double_confirm_press_is_ignored(env):
    site, sessions, registry, runner = env
    sessions.save(1, "mock", {"ok": True})
    out = await runner.start("t1", 1, intent(), "Demo")
    assert out.waiting_for["type"] == "confirm_slot"
    assert (await runner.resume("t1", "confirm", expect="confirm_slot")).status == "booked"
    assert await runner.resume("t1", "confirm", expect="confirm_slot") is None
    assert site.book_calls == 1


async def test_same_slot_never_booked_twice_across_tasks(env):
    """Idempotency key (user, service, slot): a second task for the same slot reuses the booking."""
    site, sessions, registry, runner = env
    sessions.save(1, "mock", {"ok": True})
    await runner.start("a", 1, intent(), "Demo")
    await runner.start("b", 1, intent(), "Demo")  # both offered passport-2
    first = await runner.resume("a", "confirm", expect="confirm_slot")
    second = await runner.resume("b", "confirm", expect="confirm_slot")
    assert first.state["booking"]["ref"] == second.state["booking"]["ref"]
    assert second.state["booking"]["duplicate"] is True
    assert site.book_calls == 1


async def test_keep_searching_offers_next_then_monitors(env):
    site, sessions, registry, runner = env
    sessions.save(1, "mock", {"ok": True})
    out = await runner.start("t", 1, intent(), "Demo")
    seen = [out.waiting_for["slot"]["id"]]
    while out.waiting_for:
        out = await runner.resume("t", "keep_searching", expect="confirm_slot")
        if out.waiting_for:
            seen.append(out.waiting_for["slot"]["id"])
    assert seen == ["passport-2", "passport-5", "passport-30"]
    assert out.status == "monitoring_pending" and site.book_calls == 0


async def test_reject(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    await runner.start("t", 1, intent(), "Demo")
    out = await runner.resume("t", "reject", expect="confirm_slot")
    assert out.status == "rejected" and site.book_calls == 0


async def test_no_slots_with_and_without_monitoring(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    out = await runner.start("t1", 1, intent(service="dental"), "D")
    assert out.status == "no_slots"
    out = await runner.start("t2", 1, intent(service="dental", monitor_if_none=True), "D")
    assert out.status == "monitoring_pending"


async def test_date_and_time_filters(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    # base is 2026-12-01 09:00; +30h = 2026-12-02 15:00 (afternoon)
    i = BookingIntent(action="book", service="passport", earliest=date(2026, 12, 2),
                      time_of_day="afternoon")  # fmt: skip
    out = await runner.start("t", 1, i, "D")
    assert out.waiting_for["slot"]["id"] == "passport-30"


async def test_paid_service_needs_payment_confirmation(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    await runner.start("t", 1, intent(service="visa"), "D")
    out = await runner.resume("t", "confirm", expect="confirm_slot")
    assert out.waiting_for["type"] == "confirm_payment" and site.book_calls == 0
    out = await runner.resume("t", "confirm", expect="confirm_payment")
    assert out.status == "booked" and out.state["booking"]["paid"] and site.book_calls == 1


async def test_payment_declined_books_nothing(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    await runner.start("t", 1, intent(service="visa"), "D")
    await runner.resume("t", "confirm", expect="confirm_slot")
    out = await runner.resume("t", "decline", expect="confirm_payment")
    assert out.status == "cancelled" and site.book_calls == 0


async def test_slot_taken_meanwhile_offers_next(env):
    site, sessions, _, runner = env
    sessions.save(1, "mock", {"ok": True})
    await runner.start("t", 1, intent(), "D")
    site.booked["passport-2"] = "someone-else"
    out = await runner.resume("t", "confirm", expect="confirm_slot")
    assert out.waiting_for["type"] == "confirm_slot"
    assert out.waiting_for["slot"]["id"] == "passport-5"


async def test_login_cancelled(env):
    _, _, _, runner = env
    await runner.start("t", 1, intent(), "D")
    out = await runner.resume("t", "cancel", expect="login_required")
    assert out.status == "cancelled"


async def test_password_never_in_graph_state(env):
    site, sessions, registry, runner = env
    await runner.start("t", 1, intent(), "D")
    await login(registry, sessions, "t")
    await runner.resume("t", "session_ready", expect="login_required")
    snap = await runner.graph.aget_state(runner._cfg("t"))
    assert "demo123" not in repr(snap)
    history = [repr(s) async for s in runner.graph.aget_state_history(runner._cfg("t"))]
    assert all("demo123" not in h for h in history)
