"""Multi-turn conversation tests (no Telegram, no network)."""

import asyncio
from datetime import date

import pytest

from app.agent.conversation import ConversationContext, ConversationStore, classify_reply
from app.agent.llm import LLMError
from app.bot.dialogue import respond
from app.bot.texts import T

TODAY = date(2026, 11, 28)  # Saturday
MSA = ["عذراً", "كيف يمكنني", "يرجى", "الرجاء", "هل تود", "سوف"]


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
    calls = 0

    async def generate_json(self, system, prompt):
        self.calls += 1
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


def test_store_ttl_expires_context():
    now = [0.0]
    store = ConversationStore(ttl_seconds=1800, clock=lambda: now[0])
    store.get(1).pending = "confirm"
    now[0] = 1799
    assert store.get(1).pending == "confirm"
    now[0] = 1799 + 1801
    assert store.get(1).pending is None


async def test_full_flow_with_llm_follow_ups_and_confirmation():
    llm = ScriptedLLM(
        {"action": "book", "service": None, "language": "ar"},  # "عايز أحجز ميعاد"
        {"action": "book", "service": "passport", "language": "ar"},  # "جواز سفر"
        {"action": "book", "service": "passport", "date_flexible": True, "language": "ar"},
    )
    ctx = ConversationContext()

    r = await respond(ctx, "عايز أحجز ميعاد", llm, TODAY)
    assert ctx.pending == "service" and "أنهي خدمة" in r[0]

    r = await respond(ctx, "جواز سفر", llm, TODAY)
    assert ctx.pending == "date" and "أقرب ميعاد" in r[0]
    # context was passed to the LLM
    assert '"action":"book"' in llm.prompts[1] and "service" in llm.prompts[1]
    assert "عايز أحجز ميعاد" in llm.prompts[1]

    r = await respond(ctx, "أقرب ميعاد", llm, TODAY)
    assert ctx.pending == "confirm" and "مظبوط كده؟" in r[0] and "تجديد جواز السفر" in r[0]

    r = await respond(ctx, "مظبوط", llm, TODAY)  # no LLM call
    assert len(llm.prompts) == 3
    assert "الخطوة الجاية" in r[0] and "قريب" in r[0]
    assert ctx.pending == "offer_monitor"

    r = await respond(ctx, "اه", llm, TODAY)  # no LLM call
    assert len(llm.prompts) == 3
    assert ctx.intent.monitor_if_none and ctx.pending is None
    assert r[0] == T["ar"]["monitor_saved"]


async def test_followup_question_when_is_it_understood_in_context():
    llm = ScriptedLLM(
        {"action": "book", "service": "dental", "date_flexible": True, "language": "ar"},
        {"action": "ask_availability", "service": "dental", "language": "ar"},
    )
    ctx = ConversationContext()
    await respond(ctx, "احجزلي أقرب كشف أسنان", llm, TODAY)
    r = await respond(ctx, "تمام امتي؟", llm, TODAY)
    assert len(llm.prompts) == 2  # a question goes to the LLM, not to yes/no
    assert ctx.intent.service == "dental" and ctx.intent.action == "book"
    assert ctx.pending == "offer_monitor"
    assert T["ar"]["availability_not_yet"] in r[0] and T["ar"]["offer_monitor"] in r[0]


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


async def test_monitor_requested_upfront_skips_offer():
    llm = ScriptedLLM(
        {"action": "book", "service": "passport", "date_flexible": True,
         "monitor_if_none": True, "language": "ar"},
    )  # fmt: skip
    ctx = ConversationContext()
    r = await respond(ctx, "احجزلي أقرب ميعاد جواز ولو مفيش راقب وبلغني", llm, TODAY)
    assert "هراقبلك" in r[0]
    r = await respond(ctx, "تمام", llm, TODAY)
    assert ctx.pending is None and "سجّلت إنك عايز مراقبة" in r[0]


async def test_heuristic_multi_turn_when_llm_down():
    llm = DownLLM()
    ctx = ConversationContext()
    r = await respond(ctx, "عايز احجز ميعاد", llm, TODAY)
    assert ctx.pending == "service"
    r = await respond(ctx, "جواز سفر", llm, TODAY)
    assert ctx.intent.service == "passport" and ctx.pending == "date"
    r = await respond(ctx, "بكرة الصبح", llm, TODAY)
    assert ctx.pending == "confirm"
    assert ctx.intent.earliest == date(2026, 11, 29) and ctx.intent.time_of_day == "morning"
    r = await respond(ctx, "مظبوط", llm, TODAY)
    assert "الخطوة الجاية" in r[0]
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
    assert r[0].startswith("Next step")


def test_all_arabic_templates_are_egyptian():
    assert_egyptian(T["ar"].values())


async def test_handler_keeps_message_order_and_shows_progress(monkeypatch):
    """Slow first message must still be answered before the fast second one."""
    from app.bot import handlers

    sent: list[str] = []

    class FakeBot:
        async def send_message(self, chat_id, text):
            sent.append(text)

            class M:
                message_id = 99

            return M()

        async def edit_message_text(self, text, chat_id, message_id):
            sent.append("EDIT:" + text)

        async def send_chat_action(self, *a, **kw):
            sent.append("typing")

    class FakeUser:
        id = 7
        language_code = "ar"

    class FakeMsg:
        def __init__(self, text):
            self.text, self.from_user = text, FakeUser()

            class C:
                id = 1

            self.chat = C()

        async def answer(self, text):
            sent.append(text)

    async def fake_respond(ctx, text, llm):
        await asyncio.sleep(0.3 if text == "slow" else 0)
        return [f"reply:{text}"]

    monkeypatch.setattr(handlers, "respond", fake_respond)
    monkeypatch.setattr(handlers, "get_llm", lambda: None)
    monkeypatch.setattr(handlers, "PROGRESS_AFTER_SECONDS", 0.1)
    bot = FakeBot()
    await asyncio.gather(
        handlers.on_text(FakeMsg("slow"), bot), handlers.on_text(FakeMsg("fast"), bot)
    )
    texts = [s for s in sent if s != "typing"]
    assert "typing" in sent
    assert texts == [T["ar"]["processing"], "EDIT:reply:slow", "reply:fast"]
