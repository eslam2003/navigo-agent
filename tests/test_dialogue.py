"""Multi-turn conversation tests (no Telegram, no network)."""

import asyncio
from datetime import date

import pytest

from app.agent.conversation import (
    ConversationContext,
    ConversationStore,
    classify_reply,
    is_acknowledgement,
)
from app.agent.llm import LLMError
from app.bot.dialogue import respond
from app.bot.texts import T

TODAY = date(2026, 11, 28)  # Saturday
MSA = ["عذراً", "كيف يمكنني", "يرجى", "الرجاء", "هل تود", "سوف", "لقد قمت"]


class ScriptedLLM:
    """Returns queued JSON results and records the prompts it was given."""

    name = "scripted"

    def __init__(self, *results):
        self.results = list(results)
        self.prompts: list[str] = []

    async def generate_json(self, system, prompt):
        self.prompts.append(prompt)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class DownLLM:
    name = "down"

    async def generate_json(self, system, prompt):
        raise LLMError("503")


def assert_egyptian(replies):
    for r in replies:
        for bad in MSA:
            assert bad not in r, f"MSA phrase {bad!r} in reply: {r}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("مظبوط", "yes"),
        ("اه تمام", "yes"),
        ("ايوه مظبوط كده", "yes"),
        ("yes", "yes"),
        ("👍", "yes"),
        ("لا", "no"),
        ("مش كده", "no"),
        ("no", "no"),
        ("تمام امتي؟", None),  # a question, not a confirmation
        ("جواز سفر", None),
        ("اه بس خليها بكرة الصبح لو ينفع", None),
    ],
)
def test_classify_reply(text, expected):
    assert classify_reply(text) == expected


@pytest.mark.parametrize(
    ("text", "ack"),
    [
        ("تمام", True),
        ("ماشي", True),
        ("شكراً", True),
        ("شكرا جدا", True),
        ("تسلم يا باشا", True),
        ("ok thanks", True),
        ("thank you", True),
        ("تمام امتي؟", False),
        ("خليها بكرة", False),
    ],
)
def test_acknowledgement(text, ack):
    assert is_acknowledgement(text) is ack


def test_store_ttl_expires_context():
    now = [0.0]
    store = ConversationStore(ttl_seconds=1800, clock=lambda: now[0])
    store.get(1).pending = "confirm"
    now[0] = 1799
    assert store.get(1).pending == "confirm"
    now[0] = 1799 + 1801
    assert store.get(1).pending is None


async def finalize_passport(ctx, llm):
    await respond(ctx, "عايز أحجز ميعاد", llm, TODAY)
    await respond(ctx, "جواز سفر", llm, TODAY)
    await respond(ctx, "أقرب ميعاد", llm, TODAY)
    return await respond(ctx, "مظبوط", llm, TODAY)


def passport_llm(*extra):
    return ScriptedLLM(
        {"action": "book", "service": None, "language": "ar"},
        {"action": "book", "service": "passport", "language": "ar"},
        {"action": "book", "service": "passport", "date_flexible": True, "language": "ar"},
        *extra,
    )


async def test_full_flow_with_llm_follow_ups_and_confirmation():
    llm = passport_llm()
    ctx = ConversationContext()

    r = await respond(ctx, "عايز أحجز ميعاد", llm, TODAY)
    assert ctx.pending == "service" and "أنهي خدمة" in r[0]

    r = await respond(ctx, "جواز سفر", llm, TODAY)
    assert ctx.pending == "date" and "أقرب ميعاد" in r[0]
    # context was passed to the LLM
    assert '"action":"book"' in llm.prompts[1] and "عايز أحجز ميعاد" in llm.prompts[1]

    r = await respond(ctx, "أقرب ميعاد", llm, TODAY)
    assert ctx.pending == "confirm" and "مظبوط كده؟" in r[0] and "تجديد جواز السفر" in r[0]

    r = await respond(ctx, "مظبوط", llm, TODAY)  # no LLM call
    assert len(llm.prompts) == 3
    assert r == [T["ar"]["starting"]]
    assert ctx.effect == "start_booking" and ctx.finalized and ctx.pending is None


@pytest.mark.parametrize("ack", ["تمام", "ماشي", "شكراً", "ok", "مظبوط"])
async def test_acknowledgement_after_finalize_gets_closing_reply(ack):
    llm = passport_llm()
    ctx = ConversationContext()
    await finalize_passport(ctx, llm)
    r = await respond(ctx, ack, llm, TODAY)
    assert len(llm.prompts) == 3  # no LLM call
    assert ctx.effect is None and ctx.pending is None  # nothing restarted
    assert r[0] in (T["ar"]["closing"], T["en"]["closing"])
    assert "مظبوط كده؟" not in r[0]


async def test_repeat_of_finalized_request_does_not_restart():
    llm = passport_llm(
        {"action": "ask_availability", "service": "passport", "date_flexible": True},
        {"action": "book", "service": "passport", "date_flexible": True, "language": "ar"},
    )
    ctx = ConversationContext()
    await finalize_passport(ctx, llm)
    r = await respond(ctx, "تمام امتي؟", llm, TODAY)
    assert r == [] and ctx.effect == "status"  # bot layer shows the request status
    r = await respond(ctx, "احجزلي أقرب ميعاد جواز", llm, TODAY)
    assert r == [] and ctx.effect == "status" and ctx.finalized


async def test_change_after_finalize_reopens_request():
    llm = passport_llm(
        {"action": "book", "service": "passport", "earliest": "2026-11-29",
         "latest": "2026-11-29", "language": "ar"},
    )  # fmt: skip
    ctx = ConversationContext()
    await finalize_passport(ctx, llm)
    r = await respond(ctx, "لا خليها بكرة", llm, TODAY)
    assert ctx.pending == "confirm" and not ctx.finalized and "الحد 29/11" in r[0]


async def test_rejection_then_correction():
    llm = ScriptedLLM(
        {"action": "book", "service": "dental", "date_flexible": True, "language": "ar"},
        {"action": "book", "service": "dental", "earliest": "2026-11-29", "latest": "2026-11-29",
         "time_of_day": "morning", "language": "ar"},
    )  # fmt: skip
    ctx = ConversationContext()
    await respond(ctx, "احجزلي أقرب كشف أسنان", llm, TODAY)
    r = await respond(ctx, "لا", llm, TODAY)
    assert "أغيّر إيه" in r[0] and ctx.pending is None and len(llm.prompts) == 1
    r = await respond(ctx, "خليها بكرة الصبح", llm, TODAY)
    assert ctx.pending == "confirm" and "الحد 29/11" in r[0] and "الصبح" in r[0]


async def test_monitor_requested_upfront_is_in_summary():
    llm = ScriptedLLM(
        {"action": "book", "service": "passport", "date_flexible": True,
         "monitor_if_none": True, "language": "ar"},
    )  # fmt: skip
    ctx = ConversationContext()
    r = await respond(ctx, "احجزلي أقرب ميعاد جواز ولو مفيش راقب وبلغني", llm, TODAY)
    assert T["ar"]["f_monitor"] in r[0]
    await respond(ctx, "تمام", llm, TODAY)
    assert ctx.effect == "start_booking" and ctx.intent.monitor_if_none


async def test_monitor_offer_yes_starts_monitoring():
    ctx = ConversationContext()
    await finalize_passport(ctx, passport_llm())
    ctx.pending = "offer_monitor"  # set by the bot layer when no slots were found
    r = await respond(ctx, "اه", None, TODAY)
    assert ctx.effect == "monitor_request" and ctx.intent.monitor_if_none
    assert r == [T["ar"]["monitor_saved"]] and "هراقبلك" in r[0]


async def test_heuristic_multi_turn_when_llm_down():
    llm = DownLLM()
    ctx = ConversationContext()
    await respond(ctx, "عايز احجز ميعاد", llm, TODAY)
    assert ctx.pending == "service"
    await respond(ctx, "جواز سفر", llm, TODAY)
    assert ctx.intent.service == "passport" and ctx.pending == "date"
    await respond(ctx, "بكرة الصبح", llm, TODAY)
    assert ctx.pending == "confirm"
    assert ctx.intent.earliest == date(2026, 11, 29) and ctx.intent.time_of_day == "morning"
    r = await respond(ctx, "مظبوط", llm, TODAY)
    assert r == [T["ar"]["starting"]] and ctx.effect == "start_booking"
    assert_egyptian(r)


async def test_english_conversation_gets_english_replies():
    llm = ScriptedLLM(
        {"action": "book", "service": "visa", "language": "en"},
        {"action": "book", "service": "visa", "date_flexible": True, "language": "en"},
    )
    ctx = ConversationContext()
    r = await respond(ctx, "I need a visa appointment", llm, TODAY)
    assert "nearest" in r[0]
    r = await respond(ctx, "nearest is fine", llm, TODAY)
    assert "Is that right?" in r[0]
    r = await respond(ctx, "yes", llm, TODAY)
    assert r == [T["en"]["starting"]]
    r = await respond(ctx, "thanks", llm, TODAY)
    assert r == [T["en"]["closing"]]


async def test_default_language_used_for_language_neutral_input():
    ctx = ConversationContext()
    r = await respond(ctx, "👋", DownLLM(), TODAY, default_lang="en")
    assert r == [T["en"]["unknown"]]


def test_all_arabic_templates_are_egyptian():
    assert_egyptian(T["ar"].values())


def test_templates_have_same_keys_in_both_languages():
    assert set(T["ar"]) == set(T["en"])


async def test_handler_keeps_message_order_and_shows_progress(monkeypatch):
    """Slow first message must still be answered before the fast second one."""
    from app.bot import handlers

    sent: list[str] = []

    class FakeBot:
        async def send_message(self, chat_id, text, **kw):
            sent.append(text)

            class M:
                message_id = 99

            return M()

        async def edit_message_text(self, text, chat_id, message_id):
            sent.append("EDIT:" + text)

        async def delete_message(self, chat_id, message_id):
            sent.append("DELETE")

        async def send_chat_action(self, *a, **kw):
            sent.append("typing")

    class FakeUser:
        id = 7
        language_code = "ar"
        full_name = "Test User"

    class FakeMsg:
        message_id = 1

        def __init__(self, text):
            self.text, self.from_user = text, FakeUser()

            class C:
                id = 1

            self.chat = C()

        async def answer(self, text):
            sent.append(text)

    class FakeCoordinator:
        from app.agent.prefs import PrefsStore

        prefs = PrefsStore()
        conversations = ConversationStore()
        _lock = asyncio.Lock()

        def user_lock(self, uid):
            return self._lock

        def has_login(self, uid):
            return False

        def is_duplicate(self, uid, intent):
            return False

    async def fake_respond(ctx, text, llm, default_lang="ar", force_lang=None):
        await asyncio.sleep(0.3 if text == "slow" else 0)
        return [f"reply:{text}"]

    monkeypatch.setattr(handlers, "respond", fake_respond)
    monkeypatch.setattr(handlers, "get_llm", lambda: None)
    monkeypatch.setattr(handlers, "PROGRESS_AFTER_SECONDS", 0.1)
    bot, coord = FakeBot(), FakeCoordinator()
    rawdah = object()  # not a Rawdah message, so the assistant is never called

    class _NoAssistant:
        def is_active(self, uid):  # not a flight/restaurant message, so never called
            return False

        def owns_text(self, uid, text):  # restaurant assistant routing hook
            return False

        def reset_flow(self, uid):  # mutual-exclusion clear hook
            pass

    flight = _NoAssistant()
    restaurants = _NoAssistant()
    await asyncio.wait_for(
        asyncio.gather(
            handlers.on_text(FakeMsg("slow"), bot, coord, rawdah, flight, restaurants),
            handlers.on_text(FakeMsg("fast"), bot, coord, rawdah, flight, restaurants),
        ),
        timeout=5,
    )
    texts = [s for s in sent if s != "typing"]
    assert "typing" in sent
    # the user wrote English, so the progress message follows their language
    assert texts == [T["en"]["processing"], "EDIT:reply:slow", "reply:fast"]


async def test_flight_text_routes_to_flight_not_dialogue(monkeypatch):
    """A natural-language flight message (keyword OR a two-airport route) must go to the flight
    assistant and NEVER reach the dialogue (which would show the Nusuk/mock services menu)."""
    from app.bot import handlers

    def _boom(*a, **kw):
        raise AssertionError("dialogue.respond must not be called for a flight message")

    monkeypatch.setattr(handlers, "respond", _boom)
    monkeypatch.setattr(handlers, "get_llm", lambda: None)

    class FakeUser:
        id = 7
        language_code = "ar"
        full_name = "T"

    class FakeMsg:
        message_id = 1

        def __init__(self, text):
            self.text, self.from_user = text, FakeUser()
            self.chat = type("C", (), {"id": 1})()

        async def answer(self, text):
            pass

    class FakeCoordinator:
        from app.agent.prefs import PrefsStore

        prefs = PrefsStore()
        conversations = ConversationStore()
        _lock = asyncio.Lock()

        def user_lock(self, uid):
            return self._lock

        def has_login(self, uid):
            return False

    class FakeRawdah:
        def __init__(self):
            self.called = False

    class FakeFlight:
        def __init__(self):
            self.handled: list[str] = []

        def is_active(self, uid):
            return False

        def reset_flow(self, uid):
            pass

        async def handle_text(self, uid, chat_id, lang, text):
            self.handled.append(text)

    class _NoRestaurants:
        def is_active(self, uid):
            return False

        def owns_text(self, uid, text):
            return False

        def reset_flow(self, uid):
            pass

    flight = FakeFlight()
    restaurants = _NoRestaurants()
    # the bug-report message ("طيارة" + a CAI->DXB route) plus a bare two-airport route
    for msg in ("عايز أكد حجز طيارة بكرة من القاهرة لدبي", "من القاهرة لجدة"):
        await handlers.on_text(
            FakeMsg(msg), object(), FakeCoordinator(), object(), flight, restaurants
        )
    assert flight.handled == ["عايز أكد حجز طيارة بكرة من القاهرة لدبي", "من القاهرة لجدة"]
