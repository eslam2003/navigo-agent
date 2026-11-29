"""Security part 6: encrypted Redis values, TTLs, audit log, /deletemydata."""

import json

import fakeredis
import pytest

from app.agent.intent import BookingIntent
from app.agent.requests import RedisRequestStore
from app.core import audit as audit_mod

FULL_NAME = "Mona Ezzat Hassan"


def intent(**kw):
    return BookingIntent(**{"action": "book", "service": "passport", "date_flexible": True,
                            "language": "ar", **kw})  # fmt: skip


@pytest.fixture
def r():
    return fakeredis.FakeRedis(decode_responses=True)


def test_request_values_are_encrypted_at_rest(r):
    store = RedisRequestStore(r, finished_ttl=3600)
    req, _ = store.create_or_get(7, intent(), chat_id=7, lang="ar", full_name=FULL_NAME)
    raw = r.get(f"navigo:req:{req.id}")
    assert raw.startswith("gAAAAA") and FULL_NAME not in raw and "passport" not in raw
    assert store.get(req.id).full_name == FULL_NAME
    # another process (the worker) with the same key ring reads it
    assert RedisRequestStore(r, finished_ttl=3600).get(req.id).full_name == FULL_NAME


def test_finished_requests_expire_active_ones_do_not(r):
    store = RedisRequestStore(r, finished_ttl=3600)
    req, _ = store.create_or_get(7, intent(), chat_id=7)
    assert r.ttl(f"navigo:req:{req.id}") == -1  # active: no expiry
    store.update(req.id, status="booked", booking_ref="MB-1")
    assert 0 < r.ttl(f"navigo:req:{req.id}") <= 3600
    r.delete(f"navigo:req:{req.id}")  # what the TTL does
    assert store.all() == [] and r.smembers("navigo:reqs") == set()  # index pruned


def test_legacy_plaintext_is_readable_and_resealed(r):
    store = RedisRequestStore(r, finished_ttl=3600)
    req, _ = store.create_or_get(7, intent(), chat_id=7, full_name=FULL_NAME)
    r.set(f"navigo:req:{req.id}", req.to_json())  # as written before encryption existed
    assert store.get(req.id).full_name == FULL_NAME
    assert store.reseal_all() == 1
    assert r.get(f"navigo:req:{req.id}").startswith("gAAAAA")


def test_audit_events_go_to_a_capped_list_without_free_text(r, monkeypatch):
    monkeypatch.setattr(audit_mod, "AUDIT_MAX", 3)
    audit_mod.configure(r)
    try:
        for i in range(5):
            audit_mod.audit("login_ok", user=i, site="mock", obj=object(), text=["x"])
        entries = audit_mod.recent(10)
        assert [e["user"] for e in entries] == [2, 3, 4]  # capped, newest last
        assert set(entries[0]) == {"ts", "event", "user", "site"}  # non-scalars dropped
    finally:
        audit_mod.configure(None)


async def test_booking_payment_and_login_are_audited(tmp_path, caplog):
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.requests import BookingLedger, RequestStore
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator, callback_data
    from tests.fakes import FakeAdapter, FakeSite
    from tests.test_booking_flow import FakeNotifier, do_login

    caplog.set_level("INFO", logger="navigo.audit")
    site = FakeSite({"visa": [4]})
    reg = AdapterRegistry(SessionStore(tmp_path), lambda s, st: FakeAdapter(site, st))
    notifier = FakeNotifier()
    coord = BookingCoordinator(
        BookingRunner(GraphDeps(reg, BookingLedger())), reg, RequestStore(),
        ConversationStore(), notifier,
    )  # fmt: skip
    req = await coord.start_request(1, 1, intent(service="visa"), "D", "ar")
    await do_login(coord, notifier)
    await coord.handle_login_input(1, 1, 52, "123456")
    await coord.on_button(1, 1, callback_data(req.id, "confirm"), "ar")
    await coord.on_button(1, 1, callback_data(req.id, "pay"), "ar")
    events = [json.loads(m)["event"] for m in caplog.messages if m.startswith("{")]
    assert [e for e in events if e in ("login_ok", "payment_confirmed", "booking_done")] == [
        "login_ok",
        "payment_confirmed",
        "booking_done",
    ]
    assert "demo123" not in caplog.text and "123456" not in caplog.text


async def test_delete_my_data_wipes_everything(tmp_path, r, caplog):
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.prefs import RedisPrefsStore
    from app.agent.requests import BookingLedger
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator, callback_data
    from tests.fakes import FakeAdapter, FakeSite
    from tests.test_booking_flow import FakeNotifier

    caplog.set_level("INFO", logger="navigo.audit")
    site = FakeSite({"passport": [2], "dental": []})
    sessions = SessionStore(tmp_path)
    sessions.save(1, "mock", {"ok": True})
    sessions.save(2, "mock", {"ok": True})  # another user: must survive
    reg = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
    ledger = BookingLedger()
    runner = BookingRunner(GraphDeps(reg, ledger))
    store = RedisRequestStore(r, finished_ttl=3600)
    prefs = RedisPrefsStore(r)
    convs = ConversationStore()
    coord = BookingCoordinator(runner, reg, store, convs, FakeNotifier(), prefs=prefs)

    prefs.set_lang(1, "en", "manual")
    prefs.set_lang(2, "ar", "manual")
    booked = await coord.start_request(1, 1, intent(), FULL_NAME, "ar")
    await coord.on_button(1, 1, callback_data(booked.id, "confirm"), "ar")
    await coord.start_request(1, 1, intent(service="dental", monitor_if_none=True), "x", "ar")
    other = await coord.start_request(2, 2, intent(service="dental", monitor_if_none=True),
                                      "y", "ar")  # fmt: skip
    convs.get(1).intent = intent()
    assert ledger._entries and len(store.all()) == 3

    counts = await coord.delete_user_data(1)
    assert counts == {"requests": 2, "cancelled": 1, "sessions": 1}
    assert [x.user_id for x in store.all()] == [2] and store.get(other.id) is not None
    assert prefs.get(1).lang is None and prefs.get(2).lang == "ar"
    assert sessions.load(1, "mock") is None and sessions.load(2, "mock") == {"ok": True}
    assert convs.get(1).intent is None
    assert not any(k.startswith("1:") for k in ledger._entries)
    tid = f"{booked.id}-{booked.run}"
    assert runner.checkpointer.get_tuple({"configurable": {"thread_id": tid}}) is None
    assert FULL_NAME not in str(r.keys("*")) and all(
        FULL_NAME not in (r.get(k) or "") for k in r.keys("navigo:req:*")
    )
    assert '"event":"data_deleted","user":1' in caplog.text
