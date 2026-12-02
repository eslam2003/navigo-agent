"""Rawdah reminder assistant: scheduling, cancellation, personal-data refusal, and the hard
guarantee that this feature never contacts Nusuk."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import fakeredis
import pytest

from app.agent.reminders import RedisReminderStore, Reminder, ReminderStore
from app.agent.when import parse_when
from app.bot.rawdah import RawdahAssistant, classify, has_personal_data, is_rawdah
from app.workers.events import EventQueue
from app.workers.reminders import ReminderService
from tests.test_booking_flow import FakeNotifier

TZ = ZoneInfo("Africa/Cairo")


def epoch(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi).replace(tzinfo=TZ).timestamp()


@pytest.fixture
def clock():
    return {"t": epoch(2026, 12, 2, 21, 0)}  # Wed 2026-12-02 21:00 Cairo


@pytest.fixture
def asst(clock):
    return RawdahAssistant(
        ReminderStore(),
        FakeNotifier(),
        timezone="Africa/Cairo",
        offsets_hours=[3.0, 1.0],
        clock=lambda: clock["t"],
    )


# ---------------------------------------------------------------- when.py parser


def test_parse_when_relative_and_anchors():
    now = datetime(2026, 12, 2, 21, 0)
    assert parse_when("بعد ساعتين", now) == datetime(2026, 12, 2, 23, 0)
    assert parse_when("بكرة الساعة ٩ الصبح", now) == datetime(2026, 12, 3, 9, 0)
    # explicit "today" stays today even if already passed (caller then rejects it as past)
    assert parse_when("النهارده ٥ العصر", now) == datetime(2026, 12, 2, 17, 0)
    assert parse_when("in 2 hours", now) == datetime(2026, 12, 2, 23, 0)
    assert parse_when("tomorrow 9am", now) == datetime(2026, 12, 3, 9, 0)
    assert parse_when("2026-12-15 09:30", now) == datetime(2026, 12, 15, 9, 30)
    # bare "8 o'clock" already passed today (21:00) -> tomorrow
    assert parse_when("الساعة ٨", now) == datetime(2026, 12, 3, 8, 0)
    assert parse_when("كلام من غير ميعاد", now) is None


# ---------------------------------------------------------------- classification


def test_classify():
    now = datetime(2026, 12, 2, 21, 0)
    assert classify("عايز أحجز الروضة", now)[0] == "info"
    assert classify("فكرني بكرة الساعة ٩ أحجز الروضة", now)[0] == "once"
    assert classify("ميعاد تصريحي بكرة الساعة ١٠", now)[0] == "previsit"
    assert classify("فكرني بالروضة", now)[0] == "needs_time"  # reminder word, no time
    assert classify("الباسورد بتاعي ١٢٣٤ للروضة", now)[0] == "refuse"
    assert classify("otp 123456", now)[0] == "refuse"


def test_personal_data_and_rawdah_detectors():
    assert has_personal_data("رقم الهوية 1012345678")
    assert has_personal_data("my passport number is X")
    assert has_personal_data("رمز التحقق 55")
    assert not has_personal_data("فكرني بكرة أحجز الروضة")
    assert is_rawdah("عايز الروضة") and is_rawdah("book rawdah")
    assert not is_rawdah("عايز أجدد جواز السفر")


# ---------------------------------------------------------------- scheduling


async def test_once_reminder_scheduled_and_fires(asst, clock):
    await asst.handle_text(1, 10, "ar", "فكرني بكرة الساعة ٩ الصبح أحجز الروضة")
    [r] = asst.store.list_active(1)
    assert r.kind == "once" and r.fire_at == epoch(2026, 12, 3, 9, 0)
    assert asst.notifier.texts[-1].startswith("⏰")

    events = EventQueue()
    svc = ReminderService(asst.store, events, clock=lambda: clock["t"])
    clock["t"] = epoch(2026, 12, 3, 8, 0)  # before -> nothing
    assert svc.run_due() == {"fired": 0}
    clock["t"] = epoch(2026, 12, 3, 9, 30)  # after -> fires once, then done
    assert svc.run_due() == {"fired": 1}
    assert svc.run_due() == {"fired": 0}
    assert asst.store.count_active(1) == 0
    assert events.items[0]["type"] == "reminder_due" and events.items[0]["kind"] == "once"


async def test_previsit_reminder_fires_at_each_offset(asst, clock):
    # permit tomorrow 10:00 -> reminders at 07:00 (3h) and 09:00 (1h)
    await asst.handle_text(1, 10, "ar", "ميعاد تصريحي بكرة الساعة ١٠ الصبح")
    [r] = asst.store.list_active(1)
    assert r.kind == "previsit" and r.permit_at == epoch(2026, 12, 3, 10, 0)
    assert r.fire_at == epoch(2026, 12, 3, 7, 0) and r.offsets_hours == [3.0, 1.0]

    events = EventQueue()
    svc = ReminderService(asst.store, events, clock=lambda: clock["t"])
    clock["t"] = epoch(2026, 12, 3, 7, 30)
    assert svc.run_due() == {"fired": 1}
    assert events.items[-1]["lead_hours"] == 3.0
    # still active, rescheduled to the 1h offset
    [r2] = asst.store.list_active(1)
    assert r2.fire_at == epoch(2026, 12, 3, 9, 0) and r2.offsets_hours == [1.0]
    clock["t"] = epoch(2026, 12, 3, 9, 30)
    assert svc.run_due() == {"fired": 1}
    assert events.items[-1]["lead_hours"] == 1.0
    assert asst.store.count_active(1) == 0  # all stages done


async def test_previsit_too_soon_creates_nothing(asst, clock):
    # permit only 30 min away: no 3h/1h lead fits
    await asst.handle_text(1, 10, "ar", "ميعاد تصريحي النهارده الساعة ٩ ونص بالليل")
    assert asst.store.count_active(1) == 0
    assert "قريّب" in asst.notifier.texts[-1]


async def test_past_and_too_far_rejected(asst, clock):
    await asst.handle_text(1, 10, "ar", "فكرني النهارده الساعة ٨ الصبح")  # 8am already passed (9pm)
    assert asst.store.count_active(1) == 0 and "عدّى" in asst.notifier.texts[-1]
    await asst.handle_text(1, 10, "ar", "فكرني 2027-12-01 09:00")  # > horizon (120d)
    assert asst.store.count_active(1) == 0 and "بعيد" in asst.notifier.texts[-1]


async def test_limit_enforced(clock):
    asst = RawdahAssistant(
        ReminderStore(), FakeNotifier(), timezone="Africa/Cairo",
        max_per_user=2, clock=lambda: clock["t"],
    )  # fmt: skip
    for _ in range(2):
        await asst.handle_text(1, 10, "ar", "فكرني بعد ساعتين أحجز الروضة")
    assert asst.store.count_active(1) == 2
    await asst.handle_text(1, 10, "ar", "فكرني بعد ٣ ساعات أحجز الروضة")
    assert asst.store.count_active(1) == 2 and "الحد الأقصى" in asst.notifier.texts[-1]


# ---------------------------------------------------------------- cancellation


async def test_cancel_via_assistant(asst):
    await asst.handle_text(1, 10, "ar", "فكرني بكرة الساعة ٩ أحجز الروضة")
    [r] = asst.store.list_active(1)
    await asst.cancel(1, 10, "ar", r.id)
    assert asst.store.count_active(1) == 0 and "مسحت" in asst.notifier.texts[-1]
    # another user cannot cancel it, and a missing id is reported
    await asst.cancel(99, 10, "ar", r.id)
    assert "مش موجود" in asst.notifier.texts[-1]


async def test_list_and_delete_user(asst):
    await asst.handle_text(1, 10, "ar", "فكرني بكرة الساعة ٩ أحجز الروضة")
    await asst.handle_text(1, 10, "ar", "ميعاد تصريحي بكرة الساعة ١٠ الصبح")
    await asst.list_reminders(1, 10, "ar")
    assert asst.notifier.last()["buttons"] and len(asst.notifier.last()["buttons"]) == 2
    assert await asst.delete_user(1) == 2
    assert asst.store.count_active(1) == 0


# ---------------------------------------------------------------- personal-data refusal


async def test_personal_data_is_refused_and_not_stored(asst):
    await asst.handle_text(1, 10, "ar", "الباسورد بتاعي hunter2 عايز أحجز الروضة")
    assert asst.store.count_active(1) == 0  # nothing scheduled
    assert asst.notifier.texts[-1].startswith("🚫")


# ---------------------------------------------------------------- delivery rendering


async def test_deliver_renders_text(asst):
    await asst.deliver({"type": "reminder_due", "chat_id": 10, "lang": "ar", "kind": "once",
                        "note": "جواز جاهز"})  # fmt: skip
    assert "افتكر تحجز" in asst.notifier.texts[-1] and "جواز جاهز" in asst.notifier.texts[-1]
    await asst.deliver({"type": "reminder_due", "chat_id": 10, "lang": "ar",
                        "kind": "previsit", "lead_hours": 1.0})  # fmt: skip
    assert "ساعة" in asst.notifier.texts[-1]


# ---------------------------------------------------------------- encrypted + shared store


def test_redis_store_encrypted_and_shared():
    server = fakeredis.FakeServer()
    bot = RedisReminderStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    worker = RedisReminderStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    r = bot.add(
        Reminder(id="a1", user_id=1, chat_id=10, kind="once", fire_at=epoch(2026, 12, 3, 9))
    )
    # value at rest is not plaintext JSON
    raw = bot.r.get("navigo:rem:a1")
    assert not raw.startswith("{")
    # the worker's client reads the same, decrypted reminder
    assert worker.get("a1").fire_at == r.fire_at
    assert worker.fire_due(epoch(2026, 12, 3, 9, 30))[0].reminder.id == "a1"
    assert bot.get("a1").status == "done"  # the shared transition is visible to both


# ---------------------------------------------------------------- never touches Nusuk


def test_reminder_feature_has_no_nusuk_host_or_network_code():
    """The whole feature is Telegram + Redis only: no Nusuk host/URL, no browser, no HTTP client.
    (The word "Nusuk" may appear in prose explaining that we never contact it; a host or a
    network import may not.)"""
    files = [
        "app/agent/reminders.py",
        "app/agent/when.py",
        "app/bot/rawdah.py",
        "app/workers/reminders.py",
    ]
    forbidden = (
        "nusuk.sa",
        "services.nusuk",
        "media.nusuk",
        "http://",
        "https://",
        "import httpx",
        "import requests",
        "playwright",
        "browser_use",
        "import aiohttp",
        "from app.adapters",
    )
    for f in files:
        src = Path(f).read_text(encoding="utf-8").lower()
        for token in forbidden:
            assert token not in src, f"{f} must not reference {token!r}"


def test_nusuk_not_allowlisted():
    from app.core.config import get_settings

    hosts = " ".join(get_settings().allowed_site_hosts).lower()
    assert "nusuk" not in hosts


async def test_full_flow_uses_only_notifier_and_store(asst, clock):
    """A full create->fire->deliver cycle touches nothing but the notifier and the store
    (the assistant has no adapter/registry/HTTP client at all)."""
    assert not hasattr(asst, "registry") and not hasattr(asst, "adapter_factory")
    await asst.handle_text(1, 10, "ar", "فكرني بعد ساعتين أحجز الروضة")
    events = EventQueue()
    svc = ReminderService(asst.store, events, clock=lambda: clock["t"])
    clock["t"] += 3 * 3600
    svc.run_due()
    for e in events.items:
        await asst.deliver(e)
    assert any("افتكر تحجز" in t for t in asst.notifier.texts)
